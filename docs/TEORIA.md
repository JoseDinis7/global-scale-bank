# Conteúdos teóricos aplicados ao Global-Scale Bank

Cada secção liga um conteúdo da disciplina ao que foi efectivamente implementado e testado.

## 1. Conceitos gerais — redes, sistemas operativos e linguagens

* **Redes:** rede Docker *bridge* `gsb-net` (172.28.0.0/24) com gateway 172.28.0.1, IPs fixos por
  contentor e DNS interno do Docker (`node2-europe` → 172.28.0.20). Os protocolos usados formam uma pilha
  clássica: IP → TCP → TLS 1.3 → HTTP/1.1 → REST/JSON (ou XML); PostgreSQL usa o seu protocolo próprio
  sobre TCP+TLS; NFSv4 usa RPC sobre TCP (porta 2049).
* **Sistemas operativos:** todos os serviços correm em Linux (Debian para Python/Java, Alpine para
  PostgreSQL/NFS). O NFS usa o servidor `nfsd` do **kernel**; os contentores partilham o kernel do host
  (isolamento por *namespaces* e *cgroups*).
* **Linguagens:** Python 3.12 (FastAPI) para os serviços bancários, Java 21 para o sistema legado,
  SQL (PostgreSQL), JavaScript no browser, shell script na infra-estrutura.

## 2. Arquitectura de sistemas distribuídos e paralelos

| Aspecto | Sistema centralizado | Global-Scale Bank (distribuído) |
|---|---|---|
| Dados | uma BD com todas as contas | uma BD por região + BD do coordenador |
| Falha de um componente | pára tudo | a outra réplica da região assume (failover); só com a região inteira em baixo é que ela fica indisponível — a Europa continua sempre |
| Escalabilidade | vertical | horizontal (acrescentar regiões = novo nó com o mesmo código) |
| Consistência | transacção local ACID | exige protocolo distribuído (2PC) |
| Latência | local | chamadas de rede entre nós (5–15 ms medidos no monitor) |
| Complexidade | baixa | coordenação, falhas parciais, relógios, segurança entre nós |

Modelo **cliente-servidor em camadas** com um coordenador (Nó 1) e participantes (Nós 2/3). Há
paralelismo: o PREPARE é enviado aos dois nós em simultâneo; cada serviço atende pedidos concorrentes
(thread pool do Uvicorn/Starlette e do servidor Java).

Transparências obtidas: **localização** (cliente fala só com o Nó 1; NFS montado no mesmo caminho),
**acesso** (mesma API REST independentemente da região), **falha** parcial (recuperação automática do
2PC), **concorrência** (bloqueios de linha na BD, `flock` no NFS).

## 3. Processamento e transacções distribuídas — 2PC e concorrência

* **Propriedades ACID distribuídas:** atomicidade garantida pelo 2PC (ou ambos os nós aplicam, ou
  nenhum); consistência pelas restrições `CHECK` e regras de negócio; isolamento por `SELECT ... FOR
  UPDATE` e reservas; durabilidade pelo registo do estado PREPARED/decisão em PostgreSQL.
* **2PC:** fase de votação (PREPARE) e fase de decisão (COMMIT/ABORT). O coordenador escreve a decisão
  no log antes de a comunicar (*write-ahead*). *Presumed abort*: transacção sem decisão após 60 s é
  abortada.
* **Limitação teórica:** o 2PC é *bloqueante* — se o coordenador falhar depois dos votos SIM, os
  participantes não podem decidir sozinhos. Alternativas: **3PC** (fase extra de pré-commit, não
  bloqueante sem partições), **Paxos Commit / Raft** (coordenador replicado), **Sagas** (transacções
  locais + compensações, consistência eventual).
* **Concorrência:** controlo pessimista (bloqueios de linha). Teste: 30 transferências paralelas da
  mesma conta — só as que cabem no saldo são aceites, nenhuma reserva fica pendurada, somas conservadas.
* **Idempotência** como técnica para *at-least-once delivery*: repetir uma mensagem não altera o resultado.
* **2PC vs Saga (aplicados no projecto):** as transferências entre contas do banco usam **2PC** porque os
  dois participantes (Nós 2 e 3) são nossos e sabem votar e aguardar a decisão. Os depósitos/levantamentos
  por M-Pesa/e-Mola envolvem um **sistema externo** sem fase PREPARE, por isso usam uma **Saga**:
  transacções locais em sequência, cada uma com uma compensação (reembolso da carteira, estorno na conta),
  e recuperação para a frente quando o passo seguinte é idempotente. A Saga troca a atomicidade
  imediata por **consistência eventual**, mas nunca bloqueia recursos à espera de um coordenador.

| | 2PC (transferências) | Saga (depósitos/levantamentos) |
|---|---|---|
| Participantes | controlados pelo banco | inclui um operador externo |
| Isolamento | reserva de fundos até à decisão | estados intermédios visíveis (ex.: "crédito pendente") |
| Falha | ABORT global | compensação do passo anterior |
| Bloqueio | sim, se o coordenador falhar após os votos | não |
| Consistência | atómica | eventual |

* **TCC (Try-Confirm-Cancel)** — usado nas transferências para o banco parceiro. Fica entre os dois: o
  parceiro externo oferece uma **reserva com prazo** (TRY) em vez de um voto 2PC, e o GSB decide depois
  CONFIRM ou CANCEL. Como a reserva expira sozinha, um participante nunca fica bloqueado indefinidamente
  (ao contrário do 2PC), e há isolamento melhor do que numa Saga (o crédito fica reservado, não visível).
  O protocolo trata os casos clássicos do TCC: **idempotência** (repetir TRY/CONFIRM/CANCEL não duplica),
  **cancelamento vazio** (CANCEL de algo desconhecido) e **anti-suspensão** (TRY atrasado depois do CANCEL
  é recusado graças a um *tombstone*).
* **Outbox / store-and-forward** — o parceiro grava a mensagem localmente na mesma operação que debita o
  cliente e entrega-a depois, repetindo até obter resposta definitiva. Com idempotência do lado do GSB, o
  resultado é entrega **efectivamente uma vez** (*at-least-once* + deduplicação).
* **Event sourcing** — o livro do parceiro é a sequência de eventos (journal); o estado actual é derivado
  relendo-a. Permite auditoria completa e recuperação após falha.

| | 2PC | TCC | Saga |
|---|---|---|---|
| Onde | Europa ↔ América | GSB → Banco Parceiro | M-Pesa / e-Mola |
| Participante oferece | voto + espera pela decisão | reserva com prazo | só executar / compensar |
| Isolamento | reserva de fundos | reserva do crédito | nenhum (estados intermédios visíveis) |
| Bloqueio | possível (coordenador) | não (a reserva expira) | não |

## 4. Segurança em sistemas distribuídos — TLS, JWT, SHA-256

* **Confidencialidade e autenticação do servidor:** TLS 1.3 em todas as ligações (HTTP e PostgreSQL),
  certificados X.509 emitidos por uma CA própria, verificados pelos clientes (`verify-full`).
* **Autenticação do utilizador:** JWT assinado com RSA (RS256). Criptografia assimétrica permite
  **validação descentralizada**: os Nós 2/3 e o sistema Java só precisam da chave pública. Defesa contra
  *algorithm confusion* (algoritmo fixo) e contra tokens adulterados ou expirados (testado).
* **Autorização:** RBAC com perfis ADMIN, CLIENT e SERVICE; controlo de posse por recurso
  (o `sub` do token tem de coincidir com o dono da conta).
* **Integridade:** SHA-256 sobre a representação canónica da mensagem 2PC; qualquer alteração (ex.:
  montante 10 → 1000) é detectada pelo participante. Auditoria em cadeia de hashes (como num *blockchain*
  simplificado).
* **Palavras-passe:** PBKDF2 com sal e 260 000 iterações (resistente a *rainbow tables* e lento para
  força bruta).
* Nota: SHA-256 isolado garante integridade contra erros e alterações no trajecto, mas não autenticidade
  (quem altera pode recalcular o hash); a autenticidade vem do canal TLS + JWT do coordenador. Uma
  melhoria seria assinar a mensagem (HMAC ou RSA).

## 5. Interoperabilidade de sistemas — Python ↔ Java

* Sistemas em linguagens diferentes comunicam através de **contratos de dados neutros**: XML (sistema
  legado) e JSON (plataforma), sobre HTTP — um protocolo independente da linguagem.
* O Nó 1 actua como **adaptador**: converte JSON → XML para o parceiro e XML → JSON para o resto da
  plataforma (padrão *Adapter/Anti-Corruption Layer*).
* A interoperabilidade estende-se à segurança: o Java valida o mesmo JWT RS256 com `java.security`.
* Sentido inverso: `LegacyBankClient` (Java) consome a API REST do Nó 1 (Python).
* **Rede interbancária:** a interoperabilidade passa a transportar dinheiro. Python → Java em XML (cotação, TRY/CONFIRM/CANCEL, extracto); Java → Python em JSON assinado com HMAC-SHA256 (entrega da outbox). Cada banco mantém o seu próprio livro e as suas regras (câmbio, comissão, AML, verificação do titular), e a **reconciliação** confirma que os dois livros contam a mesma história, como na compensação interbancária real (ex.: SIMO/SWIFT, mensagens ISO 20022).

## 6. Bases de dados distribuídas — fragmentação regional

* **Fragmentação horizontal primária** por região (`region = 'EUROPE'` / `'AMERICA'`); o número de conta
  codifica o fragmento (esquema de localização).
* **Alocação:** cada fragmento num site diferente (Nó 2, Nó 3), **replicado** dentro da região: primária +
  réplica síncrona (replicação física em *streaming*, PostgreSQL). Escritas só na primária; a réplica é
  *hot standby* (só leitura) e é promovida se a primária falhar.
* **Replicação síncrona vs assíncrona:** síncrona — o commit espera pela réplica (zero perda de dados,
  mais latência e risco de bloqueio se a réplica cair); assíncrona — rápida mas pode perder as últimas
  transacções num failover. O projecto usa síncrona e passa a assíncrona **só** enquanto a réplica está em
  baixo (e nesse período não faz failover para ela).
* **Failover, fencing e split-brain:** promover uma réplica exige ter a certeza de que a antiga primária
  não continua a aceitar escritas. Aqui: a instância que volta é sempre clonada de novo, e uma primária a
  mais é isolada (só leitura). Sistemas reais usam **quórum** (Raft/Paxos, ex. Patroni + etcd) para que só
  uma maioria possa eleger a primária.
* **Reconstrução:** união dos fragmentos pelo Nó 1 (lista global de contas no painel do administrador).
* **Correcção da fragmentação:** completa (todo o cliente pertence a uma região), disjunta (nenhum
  cliente em duas regiões) e reconstruível.
* **Catálogo/directório:** o Nó 1 guarda o directório de identidades (utilizador → região).
* **Transacções distribuídas** coordenadas pelo 2PC; transacções locais (consulta de saldo) são
  servidas só pelo nó da região.

## 7. Sistemas operativos distribuídos — Linux e comunicação entre nós

* Cada nó é um ambiente Linux isolado (contentor) com o seu sistema de ficheiros, processos e rede,
  semelhante a máquinas separadas; comunicam apenas por mensagens (sockets TCP).
* Serviços de SO distribuídos usados: **DNS** (resolução de nomes), **NFS** (sistema de ficheiros remoto
  integrado no VFS do kernel), **locks distribuídos** (`flock` sobre NFSv4), **monitorização/heartbeat**
  (o Nó 1 sonda os restantes a cada 10 s).
* Comandos úteis para demonstrar: `docker exec gsb-node2-europe getent hosts node3-america`,
  `docker exec gsb-node2-europe cat /proc/mounts | grep nfs`, `docker network inspect gsb-net`.

## 8. Sistemas de ficheiros distribuídos — NFS

* Arquitectura cliente-servidor: `nfs-server` exporta `/export`; cada nó monta-o (NFSv4.2/TCP).
* **Transparência de localização e de acesso:** os programas usam `open()`/`read()`/`write()` normais em
  `/mnt/gsb-shared` — não sabem que os dados estão noutro contentor.
* **Consistência:** NFS usa *close-to-open consistency* e cache de atributos (`actimeo=1` reduz o atraso
  de visibilidade a ~1 s). Escrita atómica via `rename`.
* **Concorrência:** NFSv4 integra locks com *leases*; após reinício do servidor há um *grace period* em
  que só se recuperam locks antigos — observado no projecto e tratado com escrita assíncrona.
* **Estado:** NFSv3 era *stateless*; NFSv4 é *stateful* (aberturas, locks, delegações), o que melhora
  a semântica mas obriga a recuperação de estado.
* Comparação: AFS (cache de ficheiro inteiro, callbacks), HDFS/Ceph (blocos replicados, grande escala).

## 9. OMG e OMA — CORBA vs REST/gRPC

A **OMG** (Object Management Group) definiu a **OMA** (Object Management Architecture), cujo núcleo é o
**ORB** (*Object Request Broker*): um barramento que permite a objectos em máquinas e linguagens
diferentes invocarem métodos uns dos outros como se fossem locais. **CORBA** é a especificação concreta
do ORB.

| Elemento OMA/CORBA | Função | Equivalente no Global-Scale Bank (REST) | Equivalente gRPC |
|---|---|---|---|
| ORB | transporte e encaminhamento de invocações | HTTP + DNS do Docker + Nó 1 como gateway | canal HTTP/2 |
| IDL (Interface Definition Language) | contrato independente da linguagem | OpenAPI gerado pelo FastAPI (`/api/openapi.json`); XML do parceiro | Protocol Buffers (`.proto`) |
| Stubs / Skeletons | código gerado cliente/servidor | `httpx` (cliente) e rotas FastAPI (servidor) — escritos à mão | gerados pelo `protoc` |
| IIOP / GIOP | protocolo binário entre ORBs | HTTP/1.1 + JSON (texto) sobre TLS | HTTP/2 + protobuf binário |
| Object References (IOR) | identificam objectos remotos com estado | URLs de recursos (`/api/accounts/GSB-EU-100001`) — sem estado de sessão | nome do serviço/método |
| Naming Service | localizar objectos | DNS interno (`node2-europe`) | DNS / service discovery |
| Security Service | autenticação/autorização | TLS + JWT RS256 + RBAC | TLS/mTLS + metadados |
| Transaction Service (OTS) | transacções distribuídas 2PC | coordenador 2PC próprio no Nó 1 | não normalizado (sagas) |
| Event/Notification Service | eventos assíncronos | alertas + logs no NFS (sondagem) | *streaming* |
| Lifecycle / Persistence | criação e persistência de objectos | PostgreSQL por região | — |

**Análise:**
* CORBA oferece um modelo de **objectos distribuídos** com estado e invocação síncrona de métodos;
  REST adopta **recursos sem estado** manipulados por verbos HTTP uniformes. A ausência de estado
  simplifica balanceamento e tolerância a falhas (qualquer réplica pode atender o pedido).
* CORBA tinha serviços normalizados ricos (o OTS faria o papel do nosso coordenador 2PC), mas era
  complexo, com ORBs de fornecedores diferentes frequentemente incompatíveis e dificuldade em atravessar
  *firewalls* (IIOP em portas dinâmicas). REST usa HTTP/443, universalmente suportado.
* **gRPC** recupera algumas ideias do CORBA — contrato forte (IDL = protobuf), *stubs* gerados,
  protocolo binário eficiente, *streaming* — sobre HTTP/2, sendo hoje preferido para comunicação
  interna entre microserviços de baixa latência. REST/JSON continua a ser preferido para APIs públicas e
  integração com browsers (como o frontend deste projecto).
* No projecto, o contrato equivalente à IDL é o OpenAPI gerado automaticamente; uma evolução natural
  seria usar gRPC entre o Nó 1 e os Nós 2/3 (fase 2PC) mantendo REST para o browser.

## 10. Serviços Web distribuídos — APIs REST

* Recursos identificados por URIs (`/api/transfers/{id}`), verbos HTTP com semântica (GET seguro e
  idempotente, POST cria, PATCH altera), códigos de estado significativos (201, 202, 403, 409, 422, 503).
* **Sem estado no servidor**: todo o contexto de autenticação viaja no JWT, o que permite que qualquer
  nó valide pedidos sem sessão partilhada.
* Representações JSON (e XML no parceiro), *content negotiation* via `Content-Type`/`Accept`.
* Idempotência ao nível da aplicação (`idempotency_key`) para tornar o POST seguro de repetir.
* Documentação automática OpenAPI/Swagger e colecção Postman como contrato executável.
* Composição de serviços: o Nó 1 orquestra serviços dos Nós 2/3 e do Java (*API Gateway* + *orquestrador*).
