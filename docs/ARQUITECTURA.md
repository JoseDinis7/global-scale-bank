# Arquitectura do Global-Scale Bank

## 1. Visão geral

O sistema é composto por **três nós lógicos** que só comunicam por rede (REST/JSON sobre HTTPS) e que
não partilham memória nem base de dados. Os nós regionais são **redundantes**: cada um tem duas réplicas
(aplicação + PostgreSQL) com replicação síncrona e failover automático (ver §6.1). Cada nó corre em contentores Linux próprios, numa rede Docker
privada com endereços IP fixos e nomes DNS internos.

```mermaid
flowchart TB
  subgraph Clientes
    B[Browser — painéis Cliente/Admin]
    P[Postman / testes]
  end
  subgraph N1[NÓ 1 — Central / Coordenador]
    GW[node1-central 172.28.0.10<br/>FastAPI · API Gateway<br/>Auth JWT RS256 · Coordenador 2PC<br/>Admin · Auditoria · Monitor · Frontend]
    DB1[(node1-db 172.28.0.11<br/>PostgreSQL 16<br/>users · transactions · participants<br/>audit_logs · node_alerts)]
    NFS[(nfs-server 172.28.0.12<br/>NFSv4.2 /export)]
  end
  subgraph N2[NÓ 2 — Europa]
    EU[node2-europe 172.28.0.20<br/>FastAPI · participante 2PC]
    DB2[(node2-db 172.28.0.21<br/>PostgreSQL · contas EUR)]
  end
  subgraph N3[NÓ 3 — América]
    US[node3-america 172.28.0.30<br/>FastAPI · participante 2PC]
    DB3[(node3-db 172.28.0.31<br/>PostgreSQL · contas USD)]
  end
  J[legacy-java 172.28.0.40<br/>Banco parceiro · Java 21 · XML]

  B & P -- HTTPS :8443 --> GW
  GW -- TLS 1.3 verify-full --> DB1
  GW -- HTTPS + JWT SERVICE/utilizador --> EU & US
  EU -- TLS --> DB2
  US -- TLS --> DB3
  GW -- HTTPS + XML + JWT --> J
  J -. HTTPS + JSON .-> GW
  NFS -- mount nfs4 --- GW & EU & US
```

| Componente | Imagem / tecnologia | IP | DNS interno | Porta no host |
|---|---|---|---|---|
| node1-central | Python 3.12 + FastAPI + Uvicorn (TLS) | 172.28.0.10 | `node1-central`, `node1.gsb.local` | 8443 |
| node1-db | PostgreSQL 16 (ssl=on, só hostssl) | 172.28.0.11 | `node1-db`, `db.node1.gsb.local` | — |
| nfs-server | erichough/nfs-server (NFSv4.2, kernel nfsd) | 172.28.0.12 | `nfs.gsb.local` | — |
| node2-europe | Python 3.12 + FastAPI | 172.28.0.20 | `node2-europe`, `node2.gsb.local` | 8444 |
| node2-db | PostgreSQL 16 | 172.28.0.21 | `node2-db`, `db.node2.gsb.local` | — |
| node3-america | Python 3.12 + FastAPI (mesma imagem do Nó 2) | 172.28.0.30 | `node3-america`, `node3.gsb.local` | 8445 |
| node3-db | PostgreSQL 16 | 172.28.0.31 | `node3-db`, `db.node3.gsb.local` | — |
| node2-europe-b / node2-db-b | réplicas B da Europa (aplicação / PostgreSQL réplica) | 172.28.0.22 / .23 | `node2-europe-b`, `node2-db-b` | 8447 / — |
| node3-america-b / node3-db-b | réplicas B da América | 172.28.0.32 / .33 | `node3-america-b`, `node3-db-b` | 8448 / — |
| legacy-java | Eclipse Temurin 21 (sem frameworks) | 172.28.0.40 | `legacy-java`, `legacy.gsb.local` | 8446 |

As bases de dados **não** expõem portas no host: só são alcançáveis dentro da rede `gsb-net`.
As portas 8444–8448 estão expostas apenas para demonstração (validação JWT independente, Postman).

### Porque é que o Nó 1 tem uma base de dados própria?

O coordenador 2PC tem de registar **de forma durável** a decisão global (COMMIT/ABORT) antes da fase 2;
sem isso não é possível recuperar após uma falha. Esta base de dados guarda apenas identidades, o log do
coordenador, a auditoria central e os alertas — **nunca saldos**. Os saldos existem exclusivamente nas
bases de dados regionais (Nós 2 e 3), o que demonstra que os dados não estão centralizados.

## 2. Fluxo de uma transferência distribuída (2PC)

Exemplo: Ana (GSB-EU-100001, Nó 2, 1000 EUR) transfere 100 EUR para Bruno (GSB-US-200001, Nó 3, USD).

```mermaid
sequenceDiagram
  autonumber
  participant C as Cliente (browser)
  participant N1 as Nó 1 Coordenador
  participant DB1 as BD central
  participant EU as Nó 2 Europa
  participant US as Nó 3 América
  C->>N1: POST /api/transfers (JWT, idempotency_key)
  N1->>N1: valida JWT, perfil CLIENT, montante, idempotência
  N1->>EU: GET /internal/accounts/GSB-EU-100001
  EU-->>N1: dono, estado, disponível
  N1->>DB1: INSERT transaction PENDING
  N1->>US: GET /internal/accounts/GSB-US-200001
  N1->>EU: GET /internal/exchange-rates/EUR/USD (1.085 — demo)
  N1->>N1: mensagem canónica + SHA-256
  N1->>DB1: status PREPARING + participantes
  par Fase 1 — PREPARE
    N1->>EU: PREPARE DEBIT 100.00 EUR + hash
    EU->>EU: verifica SHA-256, FOR UPDATE, saldo, reserved += 100
    EU-->>N1: VOTO SIM (PREPARED gravado)
  and
    N1->>US: PREPARE CREDIT 108.50 USD + hash
    US->>US: verifica SHA-256, conta activa, moeda
    US-->>N1: VOTO SIM
  end
  N1->>DB1: status COMMITTING (decisão durável)
  Note over N1: Fase 2 — crédito ANTES do débito
  N1->>US: COMMIT CREDIT
  US-->>N1: balance += 108.50, movimento
  N1->>EU: COMMIT DEBIT
  EU-->>N1: balance -= 100, reserved -= 100, movimento
  N1->>DB1: status COMMITTED
  N1-->>C: 201 + detalhes + hash
```

### Regras de decisão

| Situação | Acção do coordenador | Efeito na origem |
|---|---|---|
| Ambos votam SIM | grava `COMMITTING`, envia COMMIT (crédito → débito) | débito definitivo |
| Algum vota NÃO (saldo, bloqueio, moeda, hash) | grava `ABORTING`, envia ABORT a todos | reserva libertada |
| Participante não responde no PREPARE | trata como NÃO → ABORT | reserva libertada |
| Destino indisponível antes do PREPARE | `ABORTED` imediato | nada é reservado |
| Participante falha na fase 2 | mantém `COMMITTING`; o recovery repete o COMMIT | **apenas reservado** até o crédito ser confirmado |
| Coordenador reinicia | no arranque: `COMMITTING`/`ABORTING` são retomados; `PENDING/PREPARING` com > 60 s → *presumed abort* | consistente |

**Nunca há débito sem crédito:** o débito na origem só é aplicado depois de o crédito estar confirmado no
destino. Até lá, o montante fica em `accounts.reserved` (não pode ser gasto noutra operação, mas também
não saiu da conta). As restrições `CHECK (balance >= 0)`, `CHECK (reserved <= balance)` na base de dados
garantem que nenhum erro de programação produz saldos negativos.

### Idempotência

* `transactions.idempotency_key` é `UNIQUE` no Nó 1: repetir o pedido devolve a transacção original
  (HTTP 200, `idempotent_replay: true`); usar a mesma chave com dados diferentes → 409.
  Pedidos iguais em paralelo resolvem-se com `INSERT ... ON CONFLICT DO NOTHING`.
* Nos participantes, `(global_tx_id, role)` é chave primária: PREPARE/COMMIT/ABORT repetidos não
  duplicam movimentos. Um ABORT recebido antes do PREPARE grava um *tombstone* que impede um PREPARE
  atrasado de reservar fundos.

### Concorrência

* `SELECT ... FOR UPDATE` na linha da conta durante o PREPARE e o COMMIT serializa operações sobre a
  mesma conta sem bloquear contas diferentes.
* O saldo disponível é `balance - reserved`; duas transferências simultâneas não podem reservar o mesmo
  dinheiro (teste: 30 pedidos em paralelo, só os que cabem no saldo são aceites).
* O coordenador executa o PREPARE nos dois nós **em paralelo** (thread pool).

## 2.1 Depósitos e levantamentos (numerário, M-Pesa, e-Mola) — padrão Saga

O cliente pode depositar na sua conta ou levantar dela por três canais:

| Canal | Depósito | Levantamento |
|---|---|---|
| **Numerário** (balcão/ATM) | crédito imediato na conta | débito na conta + **código `LEV-xxxxxxxx`** para apresentar no balcão/ATM |
| **M-Pesa** (números 84/85) | a carteira é debitada em MZN e a conta creditada | a conta é debitada e a carteira creditada em MZN |
| **e-Mola** (números 86/87) | idem | idem |

> **M-Pesa e e-Mola são simulados.** Integrar os operadores reais exige contrato de comerciante,
> credenciais e certificação. O módulo `node1/app/mobile_money.py` reproduz o essencial: valida o número
> por operador, mantém o saldo de cada carteira (50 000 MZN iniciais, persistido na tabela
> `mobile_money_sim`), devolve referências e permite simular falhas (números terminados em `000` = não
> registado; `999` = operador indisponível). As carteiras operam em **meticais**: o valor é convertido com
> uma taxa de demonstração (EUR→MZN 69.5, USD→MZN 63.9), registada com o valor original e o convertido.

**Porque não 2PC?** O operador móvel é um sistema externo que não oferece fase PREPARE/voto: só executa
ou não executa. Usa-se por isso o padrão **Saga**: uma sequência de transacções locais, cada uma com uma
**compensação**, com o estado gravado no Nó 1 (tabela `operations`) antes e depois de cada passo.

```mermaid
stateDiagram-v2
  direction LR
  state "Depósito M-Pesa/e-Mola" as D {
    [*] --> PENDING
    PENDING --> PROVIDER_CONFIRMED: carteira debitada (COLLECT)
    PENDING --> FAILED: operador recusa
    PROVIDER_CONFIRMED --> COMPLETED: conta creditada
    PROVIDER_CONFIRMED --> PROVIDER_CONFIRMED: nó em baixo → recovery repete o crédito
    PROVIDER_CONFIRMED --> COMPENSATED: banco recusa → REFUND na carteira
  }
  state "Levantamento M-Pesa/e-Mola" as L {
    [*] --> PENDING2
    PENDING2 --> BANK_DEBITED: conta debitada
    PENDING2 --> FAILED2: saldo insuficiente
    BANK_DEBITED --> COMPLETED2: carteira creditada (PAYOUT)
    BANK_DEBITED --> COMPENSATED2: operador falha → estorno na conta
  }
```

| Falha | Tratamento | Garantia |
|---|---|---|
| Operador recusa o débito da carteira (saldo, número) | `FAILED` | nada mudou |
| Banco recusa o crédito depois de a carteira pagar | **REFUND** na carteira → `COMPENSATED` | o cliente recebe o dinheiro de volta |
| Nó regional em baixo depois de a carteira pagar | fica `PROVIDER_CONFIRMED`; o recovery repete o crédito (idempotente) até ser aplicado — **recuperação para a frente** | o dinheiro nunca se perde |
| Operador falha ao creditar a carteira num levantamento | **estorno** na conta (movimento `REVERSAL`) → `COMPENSATED` | o cliente não fica sem o dinheiro |
| Compensação impossível no momento | `COMPENSATION_PENDING`, repetida pelo recovery | eventual |
| Resultado incerto (timeout) ou queda do Nó 1 a meio | `PENDING` > 60 s: o recovery consulta o nó regional / o simulador e decide | sem duplicação |

Ordem dos passos: num **depósito** cobra-se primeiro na carteira e só depois se credita a conta; num
**levantamento** debita-se primeiro a conta e só depois se paga à carteira. Assim, o banco nunca entrega
dinheiro que não recebeu. Cada operação tem `idempotency_key` (Nó 1) e `operation_id` único (nó regional e
simulador), por isso repetir pedidos nunca duplica movimentos. A mensagem de cada operação é protegida
por SHA-256 tal como as transferências.

## 2.2 Rede interbancária com o Banco Parceiro — TCC, outbox e reconciliação

O banco parceiro (sistema legado Java, `legacy-java`) deixou de ser só consultável: os clientes do GSB
enviam-lhe dinheiro e os clientes dele enviam dinheiro para o GSB. O parceiro é **outra instituição**: não
partilha o coordenador 2PC nem as bases de dados do GSB, fala XML e tem a sua própria tabela de câmbio,
comissões e controlo de compliance. Cada sentido usa o padrão que melhor se ajusta a essa fronteira.

| Funcionalidade | Onde | Ideia |
|---|---|---|
| **Cotação** | Java `POST /legacy/interbank/quote` | o parceiro calcula o câmbio com a **sua** tabela (EUR→MZN 69.20, USD→MZN 63.75), a comissão (0,3 %, mín. 0,50, máx. 25,00) e devolve uma cotação válida 120 s, de uso único |
| **Confirmation of Payee** | Java `PartnerLedger.nameCheck` | o nome indicado é comparado com o titular, sem acentos e sem diferenças de maiúsculas: `MATCH`, `CLOSE_MATCH` (só o primeiro nome ou até 2 letras diferentes → sugere "Eduardo N.") ou `NO_MATCH` (recusa) |
| **Controlo AML** | Java | acima de 140 000 MZN equivalentes a transferência fica retida pelo compliance |
| **TCC** (Try-Confirm-Cancel) | Nó 1 `interbank.py` ↔ Java | envio GSB → Parceiro |
| **Outbox + HMAC** | Java `GsbConnector` → Nó 1 `POST /api/interbank/inbound` | envio Parceiro → GSB |
| **Event sourcing** | Java `/data/journal.log` (volume `legacy-data`) | o livro do parceiro é um journal *append-only* com `fsync`, encadeado por SHA-256, e é relido no arranque |
| **Reconciliação** | Nó 1 `POST /api/admin/interbank/reconcile` | compara os dois livros e calcula a liquidação líquida por moeda; o relatório fica no NFS |

### Envio GSB → Parceiro (TCC)

O 2PC não serve aqui: o parceiro não aceita um coordenador externo. Mas oferece uma **reserva com prazo**
(TRY), e isso permite o padrão **TCC**:

```mermaid
sequenceDiagram
  participant C as Cliente
  participant N1 as Nó 1 (orquestrador)
  participant J as Banco Parceiro (Java)
  participant N2 as Nó 2 (Europa)
  C->>N1: cotação (conta PRT, nome, montante)
  N1->>J: <quoteRequest> (XML + JWT SERVICE)
  J-->>N1: <quote> nameCheck, taxa, comissão, total, quoteId
  C->>N1: confirmar (quoteId, idempotency_key)
  N1->>J: TRY <creditTry> → reserva o crédito por 120 s (HELD)
  J-->>N1: vote READY + referência PRT-REF-…
  N1->>N2: débito (montante + comissão) — SHA-256
  N2-->>N1: saldo após
  N1->>J: CONFIRM → crédito aplicado (CONFIRMED)
  N1-->>C: COMPLETED
```

| Falha | Tratamento | Garantia |
|---|---|---|
| Parceiro recusa no TRY (titular, AML, cotação expirada/reutilizada) | `FAILED` | nada foi debitado |
| Parceiro desligado no TRY | `FAILED`; CANCEL *best effort* | nada debitado; uma reserva órfã expira sozinha |
| Débito recusado (saldo insuficiente, conta bloqueada) | **CANCEL** da reserva → `FAILED` | o parceiro não credita |
| Parceiro indisponível no CONFIRM | fica `BANK_DEBITED`; o recovery repete o CONFIRM (idempotente) a cada 10 s | crédito aplicado uma única vez |
| A reserva expira antes do CONFIRM (parceiro em baixo > 2 min) | o CONFIRM responde `EXPIRED` (409) → **estorno** na conta (montante + comissão) → `COMPENSATED` | o cliente nunca perde dinheiro |
| Queda do Nó 1 a meio | `PENDING` → CANCEL no parceiro; `PARTNER_RESERVED` → o recovery consulta o nó regional e confirma ou cancela | sem duplicação |
| TRY atrasado depois de um CANCEL | o CANCEL de uma transferência desconhecida grava um *tombstone*; o TRY é recusado | protecção contra "suspensão" do TCC |

Ordem: **reservar no parceiro → debitar no GSB → confirmar**. Nunca há crédito no parceiro sem débito no
GSB, e um débito sem crédito é sempre compensado.

### Recepção Parceiro → GSB (outbox, store-and-forward)

```mermaid
sequenceDiagram
  participant A as Admin (simula cliente do parceiro)
  participant J as Banco Parceiro (Java)
  participant N1 as Nó 1
  participant N2 as Nó 2 (Europa)
  A->>N1: simular envio (PRT-MZ-500001 → GSB-EU-100001, 5000 MZN)
  N1->>J: <sendRequest> (XML + JWT ADMIN)
  J->>J: debita o ordenante · journal · OUTBOX (PENDING_DELIVERY)
  J->>N1: POST /api/interbank/inbound (JSON, X-Partner-Signature: HMAC-SHA256)
  N1->>N2: crédito (5000 MZN × 0.01438849 = 71.94 EUR)
  N1-->>J: 200 COMPLETED (gsb_reference)
  J->>J: DELIVERED
```

| Resposta do GSB | Acção do parceiro |
|---|---|
| 200 `COMPLETED` / 202 `CREDIT_PENDING` | `DELIVERED` (o GSB assumiu a responsabilidade pelo crédito) |
| 422 (conta inexistente/bloqueada, moeda) | `REFUNDED`: devolve o valor ao ordenante |
| 503 (nó regional em baixo) / rede | mantém na **outbox** e volta a tentar a cada 10 s (*store-and-forward*) |
| 401 (assinatura/tempo) | mantém na outbox e regista o erro |

A mensagem é assinada com **HMAC-SHA256** sobre `timestamp\ncorpo`, com o segredo partilhado
`INTERBANK_HMAC_SECRET` (gerado pelos scripts de setup). O Nó 1 rejeita assinaturas inválidas e mensagens
com mais de 5 minutos (anti-replay). A idempotência usa o id do parceiro (`PRT-TX-…`), por isso uma entrega
repetida nunca credita duas vezes. Se o GSB aceitar (202) e o crédito for recusado mais tarde, o Nó 1
**devolve** a transferência ao parceiro (`POST /legacy/interbank/return` → `RETURNED`).

### Reconciliação e liquidação

No fim do dia, os bancos comparam os seus registos e liquidam a diferença. O Nó 1 pede o extracto ao Java
(`GET /legacy/interbank/statement`) e confronta cada transferência:

| Estado no GSB | Estado esperado no parceiro |
|---|---|
| OUT `COMPLETED` | `CONFIRMED` (com o mesmo montante) |
| OUT `FAILED` / `COMPENSATED` | sem registo, `REJECTED`, `CANCELLED` ou `EXPIRED` |
| IN `COMPLETED` / `CREDIT_PENDING` | `DELIVERED` |
| IN `REJECTED` / `RETURNED` | `REFUNDED` / `RETURNED` |

Resultado: `MATCHED`, `MISMATCH`, `IN_FLIGHT` (em curso) ou `PARTNER_ONLY` (sem movimento de dinheiro),
e a **posição líquida por moeda**: o que o GSB deve ao parceiro (envios + comissões) menos o que o parceiro
deve ao GSB (recepções). O relatório JSON é gravado no NFS (`reports/AAAA/MM/DD/reconciliacao-*.json`) e
fica legível pelos três nós.

## 3. Segurança

```mermaid
flowchart LR
  subgraph PKI[security/gen_certs.sh]
    CA[GSB Root CA] --> C1[cert node1] & C2[cert node2] & C3[cert node3] & CD[certs BD x3] & CJ[cert + keystore Java]
    K[RSA 2048 JWT] --> PRIV[jwt_private.pem<br/>só Nó 1] & PUB[jwt_public.pem<br/>Nós 1,2,3 e Java]
  end
```

| Mecanismo | Implementação | Onde |
|---|---|---|
| Autenticação | JWT **RS256** emitido só pelo Nó 1 (60 min; claims `sub`, `role`, `region`, `iss`, `aud`, `exp`, `jti`) | `security/gsb_security.py`, `node1/app/auth.py` |
| Validação independente | Nós 2, 3 e Java só têm a **chave pública**; validam assinatura, emissor, audiência, expiração; algoritmo fixo RS256 (impede *alg confusion*) | `regional_service/app/auth.py`, `PartnerBankServer.java` |
| Perfis | `ADMIN`, `CLIENT` e `SERVICE` (token de serviço do coordenador para os endpoints `/internal`) | dependências `require(...)` |
| Isolamento entre clientes | o nó regional compara `sub` do JWT com `accounts.user_id`; o Nó 1 reencaminha o **JWT do próprio cliente** nas consultas | `_ensure_owner_or_admin` |
| Palavras-passe | PBKDF2-HMAC-SHA256, 260 000 iterações, sal aleatório de 16 bytes | `hash_password` |
| HTTPS | Uvicorn com TLS em todos os nós; certificados com SAN dos nomes DNS/IPs; clientes internos verificam a CA (`httpx verify=ca.crt`) | `docker-compose.yml` |
| TLS nas BD | `ssl=on`, `ssl_min_protocol_version=TLSv1.2`, `pg_hba`: `hostnossl ... reject`; aplicações ligam com `sslmode=verify-full` | `database/common/00_ssl_only.sh` |
| Integridade das transacções | SHA-256 da mensagem canónica (JSON ordenado); participantes recalculam e rejeitam (422) se não coincidir; hash gravado no coordenador, nos participantes, nos movimentos e no comprovativo | `transaction_message`, `participant._check_integrity` |
| Integridade da auditoria | cada registo guarda `record_hash = SHA256(prev_hash | registo)` — cadeia verificável | `audit.verify_chain` |
| Cabeçalhos | HSTS, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy` | `node1/app/main.py` |
| XML seguro (Java) | DOCTYPE proibido (protecção XXE), processamento seguro | `PartnerBankServer.parse` |
| Canal interbancário | Nó 1 → Java: XML + JWT SERVICE (o Java exige o perfil: 403 para CLIENT). Java → Nó 1: JSON assinado com **HMAC-SHA256** + janela temporal de 5 min (anti-replay) + idempotência | `interbank.verify_signature`, `GsbConnector` |
| Integridade do livro do parceiro | journal *append-only* encadeado por SHA-256, verificado no arranque | `PartnerLedger.replay` |

## 4. Sistema de ficheiros distribuído (NFS)

* O contentor `nfs-server` (parte do Nó 1) exporta `/export` em **NFSv4.2** para a sub-rede `172.28.0.0/24`.
* Cada nó executa `mount -t nfs4 nfs.gsb.local:/ /mnt/gsb-shared` no arranque (`nfs/mount_nfs.sh`) —
  equivalente a uma entrada no `/etc/fstab` de um servidor Linux. Os contentores são `privileged` para
  poderem executar `mount`.
* Organização: `audit/AAAA/MM/DD/<nó>-<categoria>.log`, `reports/AAAA/MM/DD/…`, `receipts/AAAA/MM/DD/…`.
* **Transparência de localização:** a aplicação abre `/mnt/gsb-shared/...` como se fosse um ficheiro local;
  o kernel encaminha as operações para o servidor NFS. O mesmo caminho funciona nos três nós.
* **Acesso concorrente:** logs escritos com `O_APPEND` + `flock` exclusivo (o NFSv4 integra o protocolo de
  locks); relatórios e comprovativos escritos num ficheiro temporário e publicados com `rename` atómico.
  Teste: 3 nós escrevem 600 linhas em simultâneo no mesmo ficheiro sem linhas corrompidas.
* **Grace period:** após o servidor NFS (re)arrancar, o NFSv4 recusa novos locks durante ~90 s para
  permitir que os clientes recuperem os seus locks. Para que isso nunca bloqueie a API, as escritas de
  auditoria são feitas por uma thread dedicada (fila assíncrona); a montagem é `soft` com timeouts curtos.
* No Docker Desktop (WSL2) o módulo `nfsd` não vem carregado; o serviço `nfs-kmod` carrega-o
  (`modprobe nfsd`) e fica activo para o voltar a carregar sempre que o Docker reinicia.

## 5. Interoperabilidade Python ↔ Java

| Sentido | Formato | Exemplo |
|---|---|---|
| Python → Java | XML sobre HTTPS, com JWT | Nó 1 `POST /api/partner/validate` → `legacy-java POST /legacy/validate-account`; resposta XML convertida para JSON |
| Java → Python | JSON sobre HTTPS | `LegacyBankClient` autentica-se em `/api/auth/login` e consulta `/api/client/accounts` |
| Python → Java | XML (rede interbancária) | cotação, TRY/CONFIRM/CANCEL, extracto, envio, devolução — ver §2.2 |
| Java → Python | JSON assinado (HMAC) | entrega da outbox do parceiro em `POST /api/interbank/inbound` |

O sistema Java valida o JWT RS256 com a API padrão `java.security.Signature` — a segurança também é interoperável.

## 6. Tolerância a falhas

| Cenário | Comportamento observado (ver `tests/test_05_tolerancia_falhas.py`) |
|---|---|
| Aplicação do Nó 3 desligada (`node3-america`) | o Nó 1 passa para `node3-america-b`; transferências **continuam a ser feitas**; alerta WARNING "a outra réplica continua a servir" |
| Zona primária do Nó 3 desligada (aplicação + BD) | failover automático da BD para a réplica síncrona; transferências **concluídas** (10–20 s na transição); sem perda de dados (`tests/test_10_alta_disponibilidade.py`) |
| Região América inteira desligada (as duas réplicas) | monitor detecta DOWN em ≤ 10 s, alerta CRITICAL + auditoria + NFS; transferências para o Nó 3 → `ABORTED` sem débito; clientes da Europa continuam a operar; clientes da América recebem 503 claro |
| Nó 3 regressa | alerta UP, dados preservados (volume PostgreSQL), novas transferências concluídas |
| Nó 3 falha no COMMIT | transacção `COMMITTING`; origem com valor **reservado, não debitado**; recovery conclui automaticamente |
| Nó 3 vota NÃO | ROLLBACK global, reserva da Europa libertada |
| Coordenador reinicia com transacção pendente | recuperação no arranque a partir do log durável |
| Banco parceiro falha no CONFIRM | transferência `BANK_DEBITED`; o recovery confirma quando o parceiro volta, ou estorna se a reserva expirou (`tests/test_09_banco_parceiro.py`) |
| Banco parceiro reinicia | saldos e transferências reconstruídos a partir do journal (event sourcing) |
| Nó 2 em baixo quando o parceiro envia | a mensagem fica na outbox do parceiro e é entregue quando o Nó 2 volta |

## 6.1 Alta disponibilidade — redundância das regiões e failover automático

Cada região deixou de ser um ponto único de falha. O Nó 2 e o Nó 3 têm **duas réplicas** cada, em
"zonas" independentes (contentores, IPs e volumes separados):

| Região | Zona A | Zona B |
|---|---|---|
| Europa | `node2-europe` (.20, porta 8444) + `node2-db` (.21) | `node2-europe-b` (.22, porta 8447) + `node2-db-b` (.23) |
| América | `node3-america` (.30, porta 8445) + `node3-db` (.31) | `node3-america-b` (.32, porta 8448) + `node3-db-b` (.33) |

```mermaid
flowchart LR
  N1[Nó 1<br/>coordenador + gestor de failover] -- HTTPS --> A1[node3-america<br/>zona A]
  N1 -- HTTPS --> B1[node3-america-b<br/>zona B]
  A1 -- escrita/leitura --> P[(node3-db<br/>PRIMÁRIA)]
  B1 -- escrita/leitura --> P
  P == replicação SÍNCRONA por TLS ==> S[(node3-db-b<br/>RÉPLICA hot standby)]
```

**Três camadas de redundância:**

1. **Aplicação (activo-activo):** as duas aplicações da região atendem pedidos. O Nó 1 envia cada pedido
   à réplica que respondeu por último; se a ligação falhar (contentor parado) ou receber 503, passa à
   outra. Só repete noutra réplica quando tem a certeza de que o pedido **não** foi processado (ligação
   recusada ou 503). Um *timeout* de leitura é um resultado incerto e fica para a recuperação do 2PC/Saga.
2. **Base de dados (primária + réplica síncrona):** replicação em *streaming* do PostgreSQL por TLS
   (`hostssl replication`), com `synchronous_commit=on` e `synchronous_standby_names='*'`. **Cada commit só
   é confirmado depois de estar gravado nas duas instâncias**, por isso um failover não perde nenhuma
   transacção confirmada (incluindo estados PREPARED do 2PC). As aplicações ligam-se com
   `host=node3-db,node3-db-b target_session_attrs=read-write`: o libpq escolhe sempre a instância que aceita
   escritas.
3. **Failover automático (gestor no Nó 1, `node1/app/ha.py`):** a cada 2 s pergunta às aplicações o papel
   de cada instância (`/internal/ha/status`).

| Situação detectada | Acção |
|---|---|
| 1 primária + réplica a acompanhar | normal; a réplica fica marcada como **elegível** para failover |
| Primária deixou de responder há ≥ 4 s, réplica elegível viva | **promove** a réplica (`pg_promote`) → `FAILOVER` |
| Réplica caiu | a primária passa a **assíncrona** (para não bloquear) → `REDUNDANCY_LOST`; volta a síncrona quando a réplica regressa → `REPLICA_SYNCED` |
| Duas primárias (*split-brain*) | mantém a primária registada e **isola** a outra (`default_transaction_read_only=on` + desliga os clientes) → `SPLIT_BRAIN_FENCED` |
| Nenhuma réplica elegível | não promove (evitaria perder dados) → região indisponível, como antes |

**Pedidos durante o failover:** se nenhuma réplica conseguir responder mas houver um failover em curso,
o Nó 1 **espera** pela nova primária (até 30 s) e repete o pedido. O cliente vê apenas uma resposta mais
lenta. Medido nos testes: transferência Europa → América concluída **10–20 s** depois de a zona primária
cair; a aplicação de uma zona sozinha a cair é transparente (resposta normal).

**Regresso da zona que falhou (sem split-brain):** o arranque de cada instância
(`database/common/ha_entrypoint.sh`) pergunta à outra qual é o seu papel. Se a outra for primária, a
instância é **clonada de novo** (`pg_basebackup` por TLS) e arranca como réplica. A antiga primária nunca
volta a aceitar escritas. Se uma instância for isolada pelo Nó 1, um vigia dentro do contentor reinicia-a e
ela volta como réplica sozinha (**auto-reparação**).

**Porque é seguro (zero perda de dados):** só se promove uma réplica que estava em modo **síncrono** no
momento em que a primária foi vista pela última vez. Se a réplica tinha ficado para trás (por exemplo,
esteve em baixo e a primária passou a assíncrona), o failover **não** é feito.

**Detalhe de implementação:** as réplicas são contactadas pelo **IP fixo** (os certificados TLS incluem o
IP), e a BD com `hostaddr`. Quando um contentor pára, o DNS interno do Docker deixa de o conhecer e
reencaminha a pergunta para o DNS externo, o que pode bloquear vários segundos. As verificações são
feitas **em paralelo e com prazo**, para uma instância parada não atrasar a decisão.

## 7. Decisões técnicas

| Decisão | Justificação |
|---|---|
| 2PC aplicacional com reservas (em vez de `PREPARE TRANSACTION` do PostgreSQL) | estado visível e auditável em tabelas, sem transacções preparadas a bloquear o *vacuum*; recuperação simples |
| Crédito antes do débito na fase 2 | cumpre a regra "nunca debitar sem crédito confirmado" |
| JWT RS256 em vez de HS256 | os nós regionais validam sem conhecer o segredo de emissão |
| Mesma imagem para os Nós 2 e 3 | um só código para manter; a região é configuração (`node.env`) — como num banco real com várias regiões |
| `Decimal` + `NUMERIC(18,2)` e valores em *string* no JSON | sem erros de vírgula flutuante; a API nunca devolve montantes como `float` |
| Câmbio na BD do nó de origem, marcado `is_demo` | taxa claramente simulada, registada com valor original e convertido |
| Um *worker* Uvicorn no coordenador | o registo de transacções em curso (para não colidir com o recovery) está em memória |
| Testes só com a biblioteca padrão | o estudante não precisa de instalar dependências para validar |

## 8. Limitações do protótipo

* **Uma só máquina física:** os três nós são contentores no mesmo host; demonstra a arquitectura e a
  comunicação por rede, mas não latência geográfica real nem falhas de hardware independentes.
* **Coordenador único (SPOF):** o Nó 1 não é replicado. Se cair **depois** de os participantes votarem SIM,
  os fundos ficam reservados até o Nó 1 voltar (o bloqueio clássico do 2PC). Em produção usar-se-ia um
  coordenador replicado (Raft/Paxos) ou o padrão Saga.
* **Redundância só dentro da mesma máquina:** as duas zonas de cada região são contentores no mesmo host
  (demonstram o mecanismo, não sobrevivem a uma falha do host). Não há backups nem réplicas noutra região.
* **Failover com dois membros e um árbitro:** a decisão é tomada pelo Nó 1 (que funciona como testemunha).
  Se o próprio Nó 1 estiver em baixo não há failover automático (e o serviço também está em baixo, porque é
  a porta de entrada). Produção: gestor com quórum (Patroni + etcd/Raft, 3+ membros).
* **Disponibilidade parcial:** com a região inteira em baixo (as duas réplicas), clientes da América não
  conseguem consultar contas (CAP: o sistema escolhe consistência). Durante um failover (10–20 s) os
  pedidos dessa região ficam mais lentos.
* **Contentores privilegiados** para montar NFS; em produção o NFS seria montado pelo host (ou CSI) e o
  NFS seria protegido com Kerberos (sec=krb5p).
* **PKI e câmbio de demonstração;** chaves geradas localmente, sem revogação (CRL/OCSP) nem HSM.
* **Sem mTLS entre serviços:** a autenticação serviço-a-serviço é feita com JWT de perfil SERVICE sobre TLS.
* **Sem *rate limiting*, 2FA ou rotação de chaves JWT.**
* **O banco parceiro é simulado** (não é outra instituição real). As contas iniciais estão no código; os movimentos persistem no journal do volume `legacy-data` (`docker compose down -v` repõe tudo).
* **Canal interbancário com segredo partilhado (HMAC):** numa rede real usar-se-ia mTLS com certificados de cada instituição e assinaturas assimétricas (ex.: ISO 20022 sobre SWIFT); a liquidação é apenas calculada, não executada.
* **M-Pesa e e-Mola são simulados** (`node1/app/mobile_money.py`): não há ligação aos operadores reais,
  nem pedido de PIN por USSD/push; a confirmação do operador é automática. Numerário também é simulado
  (não há balcão/ATM real a validar o código `LEV-`).
* Sem comissões nem limites diários por cliente nos depósitos/levantamentos (só limite por operação).
