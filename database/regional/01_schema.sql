-- =====================================================================
-- Global-Scale Bank — Esquema REGIONAL (usado pelo Nó 2 Europa e Nó 3 América)
-- Cada nó tem a SUA instância PostgreSQL com este esquema e apenas os dados
-- da sua região (fragmentação horizontal por região).
-- =====================================================================
CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- Perfil dos clientes da região (o mesmo id do utilizador no Nó 1).
-- A credencial (hash da palavra-passe) fica apenas no serviço de autenticação do Nó 1.
CREATE TABLE users (
    id          UUID PRIMARY KEY,
    full_name   VARCHAR(120) NOT NULL,
    email       VARCHAR(160) NOT NULL UNIQUE,
    region      VARCHAR(10)  NOT NULL CHECK (region IN ('EUROPE','AMERICA','AFRICA')),
    created_at  TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ  NOT NULL DEFAULT now()
);

CREATE TABLE accounts (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    account_number  VARCHAR(20) NOT NULL UNIQUE,
    user_id         UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    region          VARCHAR(10) NOT NULL CHECK (region IN ('EUROPE','AMERICA','AFRICA')),
    currency        CHAR(3)     NOT NULL CHECK (currency IN ('EUR','USD','MZN')),
    balance         NUMERIC(18,2) NOT NULL DEFAULT 0,
    reserved        NUMERIC(18,2) NOT NULL DEFAULT 0,   -- fundos bloqueados por PREPARE 2PC
    status          VARCHAR(10) NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE','BLOCKED')),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT balance_not_negative  CHECK (balance >= 0),
    CONSTRAINT reserved_not_negative CHECK (reserved >= 0),
    CONSTRAINT reserved_le_balance   CHECK (reserved <= balance)
);
CREATE INDEX idx_accounts_user ON accounts(user_id);
CREATE SEQUENCE account_number_seq START 1;

-- Movimentos (extracto) confirmados nesta região
CREATE TABLE transactions (
    id                    BIGSERIAL PRIMARY KEY,
    global_tx_id          UUID,                         -- id da transacção global (Nó 1)
    account_id            UUID NOT NULL REFERENCES accounts(id),
    type                  VARCHAR(10) NOT NULL CHECK (type IN ('DEBIT','CREDIT','DEPOSIT','WITHDRAWAL','REVERSAL')),
    amount                NUMERIC(18,2) NOT NULL CHECK (amount > 0),
    currency              CHAR(3) NOT NULL,
    balance_after         NUMERIC(18,2) NOT NULL CHECK (balance_after >= 0),
    counterparty_account  VARCHAR(24),
    description           VARCHAR(160),
    integrity_hash        CHAR(64),
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT one_entry_per_role UNIQUE (global_tx_id, account_id, type)
);
CREATE INDEX idx_movements_account ON transactions(account_id, created_at DESC);

-- Estado local do participante 2PC (durável: sobrevive a reinícios do nó)
CREATE TABLE transaction_participants (
    global_tx_id    UUID NOT NULL,
    role            VARCHAR(6) NOT NULL CHECK (role IN ('DEBIT','CREDIT')),
    account_id      UUID REFERENCES accounts(id),       -- NULL em "tombstones" de ABORT
    account_number  VARCHAR(20),
    amount          NUMERIC(18,2),
    currency        CHAR(3),
    counterparty    VARCHAR(20),
    state           VARCHAR(10) NOT NULL CHECK (state IN ('PREPARED','COMMITTED','ABORTED')),
    reason          TEXT,
    integrity_hash  CHAR(64),
    message         JSONB,
    prepared_at     TIMESTAMPTZ,
    decided_at      TIMESTAMPTZ,
    PRIMARY KEY (global_tx_id, role)
);
CREATE INDEX idx_participants_state ON transaction_participants(state);

-- Depósitos e levantamentos (numerário, M-Pesa, e-Mola) aplicados nesta região.
-- O id é o da operação no Nó 1 (coordenador da Saga) — garante idempotência.
CREATE TABLE cash_operations (
    id                 UUID PRIMARY KEY,
    account_id         UUID NOT NULL REFERENCES accounts(id),
    type               VARCHAR(10) NOT NULL CHECK (type IN ('DEPOSIT','WITHDRAWAL')),
    channel            VARCHAR(8)  NOT NULL CHECK (channel IN ('CASH','MPESA','EMOLA','PARTNER')),
    amount             NUMERIC(18,2) NOT NULL CHECK (amount > 0),
    currency           CHAR(3) NOT NULL,
    external_amount    NUMERIC(18,2),
    external_currency  CHAR(3),
    exchange_rate      NUMERIC(18,8),
    phone_masked       VARCHAR(20),
    provider_reference VARCHAR(40),
    balance_after      NUMERIC(18,2) NOT NULL,
    status             VARCHAR(10) NOT NULL CHECK (status IN ('COMPLETED','REVERSED')),
    integrity_hash     CHAR(64) NOT NULL,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    reversed_at        TIMESTAMPTZ,
    reversal_reason    TEXT
);
CREATE INDEX idx_cashops_account ON cash_operations(account_id, created_at DESC);

CREATE TABLE audit_logs (
    id           BIGSERIAL PRIMARY KEY,
    ts           TIMESTAMPTZ NOT NULL DEFAULT now(),
    node         VARCHAR(20) NOT NULL,
    category     VARCHAR(20) NOT NULL,
    action       VARCHAR(60) NOT NULL,
    actor_id     VARCHAR(60),
    actor_role   VARCHAR(10),
    entity       VARCHAR(30),
    entity_id    VARCHAR(80),
    details      JSONB NOT NULL DEFAULT '{}'::jsonb,
    prev_hash    CHAR(64),
    record_hash  CHAR(64) NOT NULL
);
CREATE INDEX idx_audit_ts ON audit_logs(ts DESC);

CREATE TABLE exchange_rates (
    base_currency  CHAR(3) NOT NULL,
    quote_currency CHAR(3) NOT NULL,
    rate           NUMERIC(18,8) NOT NULL CHECK (rate > 0),
    is_demo        BOOLEAN NOT NULL DEFAULT TRUE,
    source         VARCHAR(80) NOT NULL DEFAULT 'DEMONSTRAÇÃO — taxa simulada',
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (base_currency, quote_currency)
);
INSERT INTO exchange_rates (base_currency, quote_currency, rate) VALUES
 ('EUR','USD',1.08500000), ('USD','EUR',0.92166000), ('EUR','EUR',1), ('USD','USD',1),
 ('EUR','MZN',69.50000000), ('USD','MZN',63.90000000),
 ('MZN','EUR',0.01438849), ('MZN','USD',0.01564945);
