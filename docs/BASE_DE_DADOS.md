# Bases de dados

O sistema usa **três instâncias PostgreSQL 16 independentes**, cada uma no seu contentor e volume:

| Instância | Nó | Base de dados | Conteúdo | Ficheiros SQL |
|---|---|---|---|---|
| `node1-db` | Nó 1 | `gsb_central` | identidades/credenciais, log do coordenador 2PC, auditoria central, alertas | `database/central/` |
| `node2-db` | Nó 2 | `gsb_europe` | clientes, contas (EUR), movimentos, participantes 2PC da Europa | `database/regional/` + `database/europe/` |
| `node3-db` | Nó 3 | `gsb_america` | clientes, contas (USD), movimentos, participantes 2PC da América | `database/regional/` + `database/america/` |

## Fragmentação

Fragmentação **horizontal por região**: cada cliente e a sua conta existem apenas na base de dados da sua
região. O prefixo do número de conta indica a localização (`GSB-EU-1xxxxx` → Nó 2, `GSB-US-2xxxxx` → Nó 3),
o que permite ao coordenador encaminhar pedidos sem consultar um catálogo central.
A reconstrução do conjunto global (ex.: lista de todas as contas no painel do administrador) é a **união**
dos fragmentos, feita pelo Nó 1 através das APIs regionais.

Verificação de que os dados não estão centralizados:

```powershell
docker exec gsb-node2-db psql -U gsb_europe  -d gsb_europe  -c "select account_number, balance, currency from accounts"
docker exec gsb-node3-db psql -U gsb_america -d gsb_america -c "select account_number, balance, currency from accounts"
docker exec gsb-node1-db psql -U gsb_central -d gsb_central -c "\dt"     # não existe tabela accounts no Nó 1
```

## Esquema regional (Nós 2 e 3)

```mermaid
erDiagram
  users ||--o{ accounts : "possui"
  accounts ||--o{ transactions : "movimentos"
  accounts ||--o{ transaction_participants : "participa em 2PC"
  users {
    uuid id PK "mesmo id do Nó 1"
    varchar full_name
    varchar email UK
    varchar region "EUROPE|AMERICA"
    timestamptz created_at
  }
  accounts {
    uuid id PK
    varchar account_number UK "GSB-EU-100001"
    uuid user_id FK
    varchar region
    char currency "EUR|USD"
    numeric balance "CHECK >= 0"
    numeric reserved "CHECK >= 0 e <= balance"
    varchar status "ACTIVE|BLOCKED"
    timestamptz created_at
  }
  transactions {
    bigserial id PK
    uuid global_tx_id "id no Nó 1"
    uuid account_id FK
    varchar type "DEBIT|CREDIT|DEPOSIT"
    numeric amount "CHECK > 0"
    numeric balance_after "CHECK >= 0"
    varchar counterparty_account
    char integrity_hash "SHA-256"
  }
  transaction_participants {
    uuid global_tx_id PK
    varchar role PK "DEBIT|CREDIT"
    uuid account_id FK "NULL em tombstone"
    numeric amount
    varchar state "PREPARED|COMMITTED|ABORTED"
    char integrity_hash
    jsonb message "mensagem canónica"
  }
  audit_logs {
    bigserial id PK
    varchar category
    varchar action
    jsonb details
    char prev_hash
    char record_hash
  }
  exchange_rates {
    char base_currency PK
    char quote_currency PK
    numeric rate
    boolean is_demo
  }
```

## Esquema central (Nó 1)

```mermaid
erDiagram
  users ||--o{ transactions : "inicia"
  transactions ||--|{ transaction_participants : "tem 2"
  users {
    uuid id PK
    varchar email UK
    varchar password_hash "PBKDF2-SHA256"
    varchar role "ADMIN|CLIENT"
    varchar region "NULL p/ ADMIN"
    varchar status "ACTIVE|BLOCKED"
  }
  transactions {
    uuid id PK
    varchar idempotency_key UK
    uuid initiated_by FK
    varchar source_account
    varchar destination_account
    numeric amount
    char source_currency
    numeric exchange_rate
    numeric converted_amount
    boolean rate_is_demo
    varchar status "PENDING..COMMITTED|ABORTED"
    text failure_reason
    char integrity_hash
    timestamptz decided_at
    timestamptz completed_at
  }
  transaction_participants {
    uuid transaction_id PK
    varchar role PK
    varchar node
    varchar state "PENDING|PREPARED|REFUSED|UNREACHABLE|COMMITTED|ABORTED"
    text last_error
  }
  audit_logs {
    bigserial id PK
    varchar node
    varchar category
    varchar action
    jsonb details
    char record_hash
  }
  node_alerts {
    bigserial id PK
    varchar node
    varchar severity
    varchar status
    text message
  }
```

## Depósitos e levantamentos (v1.1)

| Tabela | BD | Conteúdo |
|---|---|---|
| `operations` | Nó 1 | registo durável da Saga: tipo, canal, número (completo, para reembolsos), montantes em moeda da conta e em MZN, taxa, estado, referências do operador/compensação, código de levantamento, hash SHA-256 |
| `mobile_money_sim` | Nó 1 | livro do **simulador** M-Pesa/e-Mola: `COLLECT`, `PAYOUT`, `REFUND` por operação (`UNIQUE (operation_id, action)`); o saldo da carteira é calculado a partir daqui |
| `cash_operations` | Nós 2 e 3 | operação aplicada na conta regional (id = id no Nó 1 → idempotência), saldo após, estado `COMPLETED`/`REVERSED` |
| `transactions` | Nós 2 e 3 | novos tipos de movimento: `WITHDRAWAL` e `REVERSAL` (estorno) |
| `exchange_rates` | todas | taxas de demonstração `EUR→MZN 69.5`, `USD→MZN 63.9` (e inversas) |

**Migração de bases de dados existentes:** instalações novas recebem estas estruturas pelos scripts
`database/*/01_schema.sql`. Bases criadas antes desta versão são actualizadas automaticamente no arranque
dos serviços (`node1/app/migrations.py`, `regional_service/app/migrations.py`) — instruções idempotentes
(`CREATE TABLE IF NOT EXISTS`, `ON CONFLICT DO NOTHING`), sem perda de dados.

## Rede interbancária (v1.2)

| Tabela | BD | Conteúdo |
|---|---|---|
| `interbank_transfers` | Nó 1 | uma linha por transferência com o banco parceiro: `direction` (`OUT` GSB→parceiro, `IN` parceiro→GSB), conta GSB e conta do parceiro, `amount`/`fee`/`total` na moeda da conta GSB, `partner_amount`/`partner_currency`/`exchange_rate`, `name_check`, referência e prazo da reserva no parceiro, estado do TCC/outbox, hash SHA-256. `idempotency_key` é a chave do cliente (OUT) ou o id `PRT-TX-…` do parceiro (IN) |
| `cash_operations` | Nós 2 e 3 | novo canal `PARTNER`: o débito/crédito interbancário aplica-se como as outras operações (idempotente por id, estornável); no extracto aparece com a conta do parceiro como contraparte |
| *journal do parceiro* | volume `legacy-data` (Java) | `/data/journal.log`: um evento por linha (`seq`, `ts`, `event`, estado da transferência, saldo da conta, `prev`, `hash`), cadeia SHA-256 verificada no arranque |

Estados de `interbank_transfers`: OUT — `PENDING`, `PARTNER_RESERVED`, `BANK_DEBITED`, `COMPLETED`, `FAILED`,
`COMPENSATION_PENDING`, `COMPENSATED`; IN — `RECEIVED`, `CREDIT_PENDING`, `COMPLETED`, `REJECTED`, `RETURNED`.

## Replicação e alta disponibilidade (v1.3)

| Instância | Papel inicial | Volume | Notas |
|---|---|---|---|
| `node2-db` / `node3-db` | primária (initdb + esquema + dados) | `node*-db-data` | aceita escritas |
| `node2-db-b` / `node3-db-b` | réplica síncrona (`pg_basebackup`) | `node*-db-b-data` | *hot standby*, só leitura |

* Replicação física em *streaming* por TLS: `pg_hba` → `hostssl replication all 172.28.0.0/24 scram-sha-256`;
  `wal_level=replica`, `synchronous_commit=on`, `synchronous_standby_names='*'` (gerido automaticamente:
  vazio enquanto a réplica está em baixo).
* Os papéis trocam-se num failover: a réplica é promovida (`pg_promote`) e a antiga primária, quando
  volta, é clonada de novo como réplica (`database/common/ha_entrypoint.sh`).
* Ver papéis: `docker exec gsb-node3-db-b psql -U gsb_america -d gsb_america -c "select pg_is_in_recovery()"`;
  estado da replicação na primária: `select application_name, state, sync_state from pg_stat_replication`.
* Tabela `ha_events` (Nó 1): histórico de `PRIMARY_LOST`, `FAILOVER`, `REDUNDANCY_LOST`, `REPLICA_SYNCED`,
  `SPLIT_BRAIN_FENCED`.

## Integridade

| Mecanismo | Exemplos |
|---|---|
| Chaves primárias | `UUID` em utilizadores/contas/transacções; chave composta `(global_tx_id, role)` nos participantes |
| Chaves estrangeiras | `accounts.user_id → users.id` (`ON DELETE RESTRICT`), `transactions.account_id → accounts.id`, `transaction_participants.transaction_id → transactions.id` |
| Unicidade | `email`, `account_number`, `idempotency_key`, `(global_tx_id, account_id, type)` nos movimentos |
| Restrições `CHECK` | `balance >= 0`, `reserved <= balance`, `amount > 0`, `source_account <> destination_account`, domínios de `status`/`role`/`currency` |
| Índices | `idx_accounts_user`, `idx_movements_account (account_id, created_at DESC)`, `idx_tx_status`, `idx_tx_initiated`, `idx_audit_ts`, `idx_participants_state` |
| Precisão | `NUMERIC(18,2)` para montantes, `NUMERIC(18,8)` para taxas; `Decimal` em Python |
| Transacções locais | cada operação de participante é uma transacção ACID com `SELECT ... FOR UPDATE` |

## TLS

Cada instância arranca com `ssl=on` e certificado próprio emitido pela CA do projecto. O `pg_hba.conf`
(gerado por `database/common/00_ssl_only.sh`) só aceita `hostssl` com SCRAM-SHA-256 e rejeita
explicitamente `hostnossl`. As aplicações ligam com `sslmode=verify-full` (verificam a CA e o nome do
servidor). Confirmar:

```sql
SELECT ssl, version, cipher FROM pg_stat_ssl WHERE pid = pg_backend_pid();
```
