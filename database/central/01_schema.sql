-- =====================================================================
-- Global-Scale Bank — Base de dados do NÓ 1 (Servidor Central / Coordenador)
-- Guarda: identidades e perfis de acesso, log durável do coordenador 2PC,
-- auditoria centralizada e alertas de disponibilidade dos nós.
-- NÃO guarda saldos: os saldos vivem apenas nas bases regionais (Nós 2 e 3).
-- =====================================================================
CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE users (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    full_name      VARCHAR(120) NOT NULL,
    email          VARCHAR(160) NOT NULL UNIQUE,
    password_hash  VARCHAR(200) NOT NULL,              -- PBKDF2-HMAC-SHA256 + sal
    role           VARCHAR(10)  NOT NULL CHECK (role IN ('ADMIN','CLIENT')),
    region         VARCHAR(10)  CHECK (region IN ('EUROPE','AMERICA','AFRICA')),
    status         VARCHAR(10)  NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE','BLOCKED')),
    created_at     TIMESTAMPTZ  NOT NULL DEFAULT now(),
    last_login_at  TIMESTAMPTZ,
    CONSTRAINT client_has_region CHECK (role = 'ADMIN' OR region IS NOT NULL)
);
CREATE INDEX idx_users_role ON users(role);

-- Log do coordenador 2PC (uma linha por transferência global)
CREATE TABLE transactions (
    id                   UUID PRIMARY KEY,
    idempotency_key      VARCHAR(100) NOT NULL UNIQUE,   -- impede transferências duplicadas
    initiated_by         UUID NOT NULL REFERENCES users(id),
    source_account       VARCHAR(20) NOT NULL,
    source_region        VARCHAR(10) NOT NULL CHECK (source_region IN ('EUROPE','AMERICA','AFRICA')),
    destination_account  VARCHAR(20) NOT NULL,
    destination_region   VARCHAR(10) CHECK (destination_region IN ('EUROPE','AMERICA','AFRICA')),
    amount               NUMERIC(18,2) NOT NULL CHECK (amount > 0),
    source_currency      CHAR(3) NOT NULL,
    exchange_rate        NUMERIC(18,8),
    converted_amount     NUMERIC(18,2) CHECK (converted_amount > 0),
    destination_currency CHAR(3),
    rate_is_demo         BOOLEAN NOT NULL DEFAULT FALSE,
    description          VARCHAR(140),
    status               VARCHAR(12) NOT NULL CHECK (status IN
                           ('PENDING','PREPARING','COMMITTING','COMMITTED','ABORTING','ABORTED')),
    failure_reason       TEXT,
    integrity_hash       CHAR(64),                       -- SHA-256 da mensagem canónica
    recovery_attempts    INTEGER NOT NULL DEFAULT 0,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_at           TIMESTAMPTZ,
    completed_at         TIMESTAMPTZ,
    CONSTRAINT different_accounts CHECK (source_account <> destination_account)
);
CREATE INDEX idx_tx_status      ON transactions(status);
CREATE INDEX idx_tx_initiated   ON transactions(initiated_by, created_at DESC);
CREATE INDEX idx_tx_accounts    ON transactions(source_account, destination_account);

-- Estado de cada participante na visão do coordenador
CREATE TABLE transaction_participants (
    transaction_id  UUID NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
    role            VARCHAR(6)  NOT NULL CHECK (role IN ('DEBIT','CREDIT')),
    node            VARCHAR(20) NOT NULL,
    region          VARCHAR(10) NOT NULL,
    account_number  VARCHAR(20) NOT NULL,
    amount          NUMERIC(18,2) NOT NULL,
    currency        CHAR(3) NOT NULL,
    state           VARCHAR(12) NOT NULL DEFAULT 'PENDING' CHECK (state IN
                      ('PENDING','PREPARED','REFUSED','UNREACHABLE','COMMITTED','ABORTED')),
    last_error      TEXT,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (transaction_id, role)
);

CREATE TABLE audit_logs (
    id           BIGSERIAL PRIMARY KEY,
    ts           TIMESTAMPTZ NOT NULL DEFAULT now(),
    node         VARCHAR(20) NOT NULL,
    category     VARCHAR(20) NOT NULL,     -- AUTH, TRANSFER, 2PC, ADMIN, SECURITY, SYSTEM
    action       VARCHAR(60) NOT NULL,
    actor_id     VARCHAR(60),
    actor_role   VARCHAR(10),
    entity       VARCHAR(30),
    entity_id    VARCHAR(80),
    details      JSONB NOT NULL DEFAULT '{}'::jsonb,
    ip_address   VARCHAR(60),
    prev_hash    CHAR(64),
    record_hash  CHAR(64) NOT NULL         -- SHA-256 encadeado
);
CREATE INDEX idx_audit_ts ON audit_logs(ts DESC);
CREATE INDEX idx_audit_category ON audit_logs(category);

CREATE TABLE node_alerts (
    id          BIGSERIAL PRIMARY KEY,
    ts          TIMESTAMPTZ NOT NULL DEFAULT now(),
    node        VARCHAR(20) NOT NULL,
    severity    VARCHAR(8)  NOT NULL CHECK (severity IN ('INFO','WARNING','CRITICAL')),
    status      VARCHAR(8)  NOT NULL CHECK (status IN ('UP','DOWN','DEGRADED')),
    message     TEXT NOT NULL
);
CREATE INDEX idx_alerts_ts ON node_alerts(ts DESC);

-- Taxas de câmbio de referência (cópia de demonstração; a usada no 2PC vem do nó de origem)
CREATE TABLE exchange_rates (
    base_currency  CHAR(3) NOT NULL,
    quote_currency CHAR(3) NOT NULL,
    rate           NUMERIC(18,8) NOT NULL CHECK (rate > 0),
    is_demo        BOOLEAN NOT NULL DEFAULT TRUE,
    source         VARCHAR(80) NOT NULL DEFAULT 'DEMONSTRAÇÃO — taxa simulada',
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (base_currency, quote_currency)
);

-- Depósitos e levantamentos: registo durável do orquestrador (padrão Saga) no Nó 1.
-- Cada operação envolve um sistema externo (carteira móvel ou numerário) e a conta regional.
CREATE TABLE operations (
    id                     UUID PRIMARY KEY,
    idempotency_key        VARCHAR(100) NOT NULL UNIQUE,
    user_id                UUID NOT NULL REFERENCES users(id),
    account_number         VARCHAR(20) NOT NULL,
    region                 VARCHAR(10) NOT NULL CHECK (region IN ('EUROPE','AMERICA','AFRICA')),
    type                   VARCHAR(10) NOT NULL CHECK (type IN ('DEPOSIT','WITHDRAWAL')),
    channel                VARCHAR(8)  NOT NULL CHECK (channel IN ('CASH','MPESA','EMOLA')),
    phone                  VARCHAR(12),            -- necessário para reembolsos/envios na recuperação
    phone_masked           VARCHAR(20),
    amount                 NUMERIC(18,2) NOT NULL CHECK (amount > 0),
    currency               CHAR(3) NOT NULL,
    external_amount        NUMERIC(18,2),
    external_currency      CHAR(3),
    exchange_rate          NUMERIC(18,8),
    rate_is_demo           BOOLEAN NOT NULL DEFAULT FALSE,
    description            VARCHAR(140),
    status                 VARCHAR(22) NOT NULL CHECK (status IN ('PENDING','PROVIDER_CONFIRMED','BANK_DEBITED',
                             'COMPLETED','FAILED','COMPENSATION_PENDING','COMPENSATED')),
    provider_reference     VARCHAR(40),
    compensation_reference VARCHAR(40),
    withdrawal_code        VARCHAR(20),
    balance_after          NUMERIC(18,2),
    failure_reason         TEXT,
    integrity_hash         CHAR(64) NOT NULL,
    recovery_attempts      INTEGER NOT NULL DEFAULT 0,
    created_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at           TIMESTAMPTZ
);
CREATE INDEX idx_ops_user   ON operations(user_id, created_at DESC);
CREATE INDEX idx_ops_status ON operations(status);

-- SIMULADOR das carteiras móveis M-Pesa / e-Mola (não é a API real dos operadores).
-- Saldo da carteira = 50 000 MZN iniciais + entradas - saídas registadas aqui.
CREATE TABLE mobile_money_sim (
    reference     VARCHAR(40) PRIMARY KEY,
    operation_id  UUID NOT NULL,
    action        VARCHAR(8) NOT NULL CHECK (action IN ('COLLECT','PAYOUT','REFUND')),
    channel       VARCHAR(8) NOT NULL CHECK (channel IN ('MPESA','EMOLA')),
    phone         VARCHAR(12) NOT NULL,
    amount_mzn    NUMERIC(18,2) NOT NULL CHECK (amount_mzn > 0),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT one_action_per_operation UNIQUE (operation_id, action)
);
CREATE INDEX idx_mm_phone ON mobile_money_sim(channel, phone);

-- Rede interbancária com o Banco Parceiro (Java): envios TCC e recepções via outbox do parceiro
CREATE TABLE interbank_transfers (
    id                 UUID PRIMARY KEY,
    direction          VARCHAR(3)  NOT NULL CHECK (direction IN ('OUT','IN')),   -- OUT: GSB -> parceiro · IN: parceiro -> GSB
    idempotency_key    VARCHAR(100) NOT NULL UNIQUE,  -- OUT: chave do cliente · IN: id da transferência no parceiro
    user_id            UUID REFERENCES users(id),
    account_number     VARCHAR(20) NOT NULL,          -- conta GSB
    region             VARCHAR(10) CHECK (region IN ('EUROPE','AMERICA','AFRICA')),
    holder_name        VARCHAR(120),
    partner_account    VARCHAR(20) NOT NULL,
    partner_holder     VARCHAR(120),
    partner_reference  VARCHAR(40),
    partner_expires_at VARCHAR(40),                   -- prazo da reserva TCC no parceiro
    quote_id           VARCHAR(20),
    name_check         VARCHAR(12),                   -- Confirmation of Payee: MATCH / CLOSE_MATCH
    amount             NUMERIC(18,2) NOT NULL CHECK (amount > 0),   -- moeda da conta GSB
    fee                NUMERIC(18,2) NOT NULL DEFAULT 0,
    total              NUMERIC(18,2) NOT NULL,        -- OUT: debitado (montante + comissão) · IN: creditado
    currency           CHAR(3) NOT NULL,
    partner_amount     NUMERIC(18,2),
    partner_currency   CHAR(3),
    exchange_rate      NUMERIC(18,8),
    description        VARCHAR(140),
    status             VARCHAR(22) NOT NULL CHECK (status IN ('PENDING','PARTNER_RESERVED','BANK_DEBITED','COMPLETED',
                         'FAILED','COMPENSATION_PENDING','COMPENSATED','RECEIVED','CREDIT_PENDING','REJECTED','RETURNED')),
    balance_after      NUMERIC(18,2),
    failure_reason     TEXT,
    integrity_hash     CHAR(64),
    recovery_attempts  INTEGER NOT NULL DEFAULT 0,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at       TIMESTAMPTZ
);
CREATE INDEX idx_ib_user   ON interbank_transfers(user_id, created_at DESC);
CREATE INDEX idx_ib_status ON interbank_transfers(status);

-- Alta disponibilidade: histórico de failovers e de perda/reposição de redundância
CREATE TABLE ha_events (
    id        BIGSERIAL PRIMARY KEY,
    ts        TIMESTAMPTZ NOT NULL DEFAULT now(),
    region    VARCHAR(10) NOT NULL,
    event     VARCHAR(30) NOT NULL,   -- PRIMARY_LOST, FAILOVER, REPLICA_SYNCED, REDUNDANCY_LOST, SPLIT_BRAIN_FENCED...
    severity  VARCHAR(8)  NOT NULL,
    message   TEXT NOT NULL,
    details   JSONB
);
CREATE INDEX idx_ha_ts ON ha_events(ts DESC);
