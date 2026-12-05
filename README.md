# Global-Scale Bank

Protótipo académico de uma **plataforma bancária digital distribuída** — ISUTC, disciplina de
Sistemas Distribuídos e Paralelos (exame prático laboratorial).

Três nós independentes, ligados por uma rede Docker privada, gerem clientes, contas e
transferências entre a **Europa** e a **América**. As transferências entre regiões usam um
**Two-Phase Commit (2PC)** real sobre duas instâncias PostgreSQL diferentes.

| Nó | Contentores | Função |
|---|---|---|
| **Nó 1 — Central / Coordenador** | `node1-central`, `node1-db`, `nfs-server` | API Gateway, autenticação JWT, coordenador 2PC, administração, auditoria, monitorização, frontend, servidor NFS |
| **Nó 2 — Europa** | `node2-europe` + `node2-db` (zona A), `node2-europe-b` + `node2-db-b` (zona B) | Serviço bancário regional (EUR), participante 2PC — **duas réplicas** com PostgreSQL primária + réplica síncrona |
| **Nó 3 — América** | `node3-america` + `node3-db` (zona A), `node3-america-b` + `node3-db-b` (zona B) | Serviço bancário regional (USD), participante 2PC — **duas réplicas**, failover automático |
| Banco parceiro | `legacy-java` | Sistema legado em Java (HTTPS + XML): validação de contas e rede interbancária (TCC, outbox, journal) |

Funcionalidades principais: transferências Europa ↔ América com **2PC** e câmbio de demonstração;
**depósitos e levantamentos** pelo próprio cliente por **numerário**, **M-Pesa** ou **e-Mola** (operadores
**simulados**, orquestrados com o padrão **Saga**); **rede interbancária com o banco parceiro Java**
(envios com **TCC**, verificação do titular, câmbio e comissão do parceiro, controlo AML; recepções por
**outbox** assinada com HMAC; journal com *event sourcing*; reconciliação e liquidação); painéis do cliente e
do administrador; JWT, TLS e SHA-256; NFS partilhado; tolerância a falhas com recuperação automática;
**alta disponibilidade**: se um servidor de uma região cair, as transferências continuam a ser feitas pela
outra réplica (replicação síncrona do PostgreSQL e failover automático, sem perda de dados).

```mermaid
flowchart LR
  U[Browser / Postman] -- HTTPS 8443 --> N1
  subgraph gsb-net 172.28.0.0/24
    N1[Nó 1 node1-central<br/>FastAPI · JWT · 2PC] -- TLS --> DB1[(node1-db<br/>PostgreSQL)]
    N1 -- HTTPS + JWT --> N2[Nó 2 node2-europe<br/>FastAPI]
    N1 -- HTTPS + JWT --> N3[Nó 3 node3-america<br/>FastAPI]
    N2 -- TLS --> DB2[(node2-db<br/>PostgreSQL EUR)]
    N3 -- TLS --> DB3[(node3-db<br/>PostgreSQL USD)]
    N1 -- HTTPS + XML --> J[legacy-java<br/>Banco parceiro]
    NFS[(nfs-server<br/>NFSv4)] --- N1 & N2 & N3
  end
```

## Início rápido

Requisitos: **Docker Desktop** (Windows/macOS) ou Docker Engine + Compose v2 (Linux), Git e ~6 GB livres em disco.
Python 3.10+ só é necessário para executar os testes automáticos.

```powershell
git clone <url-do-repositorio> global-scale-bank
cd global-scale-bank
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1     # Windows
# ou:  sh scripts/setup.sh                                       # Linux / macOS / Git Bash
```

O script cria o `.env` com segredos aleatórios e executa `docker compose up -d --build`. No primeiro
arranque são gerados automaticamente a CA, os certificados TLS e as chaves JWT (`certificates/`).

Abra **https://localhost:8443** (o browser avisa que a CA de demonstração não é confiável — aceite, ou
importe `certificates/ca/ca.crt` como autoridade de confiança).

| Perfil | Email | Palavra-passe | Conta |
|---|---|---|---|
| Administrador | `admin@gsb.local` | `Admin@2026` | — |
| Cliente Europa | `ana.silva@gsb.local` | `Cliente@2026` | GSB-EU-100001 · 1000.00 EUR |
| Cliente Europa | `carlos.mendes@gsb.local` | `Cliente@2026` | GSB-EU-100002 · 2500.00 EUR |
| Cliente América | `bruno.costa@gsb.local` | `Cliente@2026` | GSB-US-200001 · 500.00 USD |
| Cliente América | `diana.lopes@gsb.local` | `Cliente@2026` | GSB-US-200002 · 1200.00 USD |

Testes automáticos (com os contentores a correr): `python tests/run_all.py` (10 suites).
Documentação interactiva da API: https://localhost:8443/api/docs.

## Documentação

| Documento | Conteúdo |
|---|---|
| [docs/FASES.md](docs/FASES.md) | Guia de implementação das **13 fases**: ferramentas, comandos, ficheiros, resultados esperados, testes e erros comuns |
| [docs/ARQUITECTURA.md](docs/ARQUITECTURA.md) | Arquitectura, protocolo 2PC, segurança, NFS, decisões técnicas e limitações |
| [docs/BASE_DE_DADOS.md](docs/BASE_DE_DADOS.md) | Esquema das três bases de dados e fragmentação regional |
| [docs/API.md](docs/API.md) | Referência dos endpoints REST |
| [docs/TEORIA.md](docs/TEORIA.md) | Os 10 conteúdos teóricos da disciplina aplicados ao projecto (incl. OMG/OMA/CORBA) |
| [docs/ROTEIRO_DEMONSTRACAO.md](docs/ROTEIRO_DEMONSTRACAO.md) | Roteiro passo-a-passo para a demonstração laboratorial |
| [docs/EVIDENCIAS.md](docs/EVIDENCIAS.md) | Evidências dos testes (transferências, comunicação, NFS, segurança, falhas) |
| [docs/RELATORIO_TECNICO.pdf](docs/RELATORIO_TECNICO.pdf) | Relatório técnico |
| [tests/postman/](tests/postman/) | Colecção Postman (63 pedidos, 65 asserções) |

## Estrutura

```
global-scale-bank/
├── frontend/            Páginas HTML/CSS/JS (Bootstrap): login, painel do cliente, painel do administrador
├── node1/               Nó 1: FastAPI — gateway, auth JWT, coordenador 2PC, admin, auditoria, monitor
├── regional_service/    Código do serviço regional (mesma imagem para os Nós 2 e 3)
├── node2_europe/        Configuração do Nó 2 (node.env)
├── node3_america/       Configuração do Nó 3 (node.env)
├── legacy_java/         Banco parceiro em Java 21 (servidor HTTPS/XML + cliente Java -> Python)
├── database/            Esquemas SQL (central e regional), dados de demonstração, política TLS do PostgreSQL
├── nfs/                 Biblioteca de acesso ao NFS e script de montagem nos nós
├── security/            Biblioteca de segurança (JWT RS256, PBKDF2, SHA-256) e gerador da PKI
├── certificates/        Gerado no 1.º arranque (CA, certificados TLS, chaves JWT) — não versionado
├── scripts/             setup.ps1 / setup.sh e gerador do relatório PDF
├── tests/               Testes de integração (Python, sem dependências) + colecção Postman
├── docs/                Documentação, imagens e relatório
├── docker-compose.yml
└── .env.example
```

## Comandos úteis

```powershell
docker compose ps                        # estado dos contentores
docker compose logs -f node1-central     # logs do coordenador
docker compose stop node3-america node3-db                 # falha da zona A da América -> failover para a zona B
docker compose start node3-db node3-america                # a zona volta como réplica (redundância reposta)
docker compose stop node3-america node3-america-b          # região América inteira em baixo
docker compose start node3-america node3-america-b
docker compose down                      # parar tudo (mantém os dados)
docker compose down -v                   # parar e APAGAR as bases de dados (repõe os dados de demonstração)
```

## Limitações (resumo)

É um protótipo académico: os três nós correm numa só máquina; o coordenador 2PC é único (não replicado),
pelo que uma falha prolongada do Nó 1 depois do PREPARE deixa fundos reservados até ele voltar (bloqueio
clássico do 2PC); a CA e a taxa de câmbio são de demonstração; **M-Pesa e e-Mola são simulados** (sem
ligação aos operadores reais); **o banco parceiro também é simulado** (canal autenticado com segredo partilhado HMAC, não mTLS); a
redundância das regiões está na mesma máquina e o failover é decidido pelo Nó 1 (sem quórum).
Ver a secção completa em [docs/ARQUITECTURA.md](docs/ARQUITECTURA.md#limitações-do-protótipo).
