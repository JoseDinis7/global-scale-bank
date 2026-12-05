"""Migrações idempotentes aplicadas no arranque do Nó 1 (ver regional_service/app/migrations.py)."""
from .db import pool

STATEMENTS = [
    # v1.1 — depósitos e levantamentos (Saga) e simulador de carteiras móveis
    """CREATE TABLE IF NOT EXISTS operations (
        id UUID PRIMARY KEY,
        idempotency_key VARCHAR(100) NOT NULL UNIQUE,
        user_id UUID NOT NULL REFERENCES users(id),
        account_number VARCHAR(20) NOT NULL,
        region VARCHAR(10) NOT NULL CHECK (region IN ('EUROPE','AMERICA','AFRICA')),
        type VARCHAR(10) NOT NULL CHECK (type IN ('DEPOSIT','WITHDRAWAL')),
        channel VARCHAR(8) NOT NULL CHECK (channel IN ('CASH','MPESA','EMOLA')),
        phone VARCHAR(12), phone_masked VARCHAR(20),
        amount NUMERIC(18,2) NOT NULL CHECK (amount > 0),
        currency CHAR(3) NOT NULL,
        external_amount NUMERIC(18,2), external_currency CHAR(3), exchange_rate NUMERIC(18,8),
        rate_is_demo BOOLEAN NOT NULL DEFAULT FALSE,
        description VARCHAR(140),
        status VARCHAR(22) NOT NULL CHECK (status IN ('PENDING','PROVIDER_CONFIRMED','BANK_DEBITED',
            'COMPLETED','FAILED','COMPENSATION_PENDING','COMPENSATED')),
        provider_reference VARCHAR(40), compensation_reference VARCHAR(40), withdrawal_code VARCHAR(20),
        balance_after NUMERIC(18,2), failure_reason TEXT, integrity_hash CHAR(64) NOT NULL,
        recovery_attempts INTEGER NOT NULL DEFAULT 0,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        completed_at TIMESTAMPTZ)""",
    "CREATE INDEX IF NOT EXISTS idx_ops_user ON operations(user_id, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_ops_status ON operations(status)",
    """CREATE TABLE IF NOT EXISTS mobile_money_sim (
        reference VARCHAR(40) PRIMARY KEY,
        operation_id UUID NOT NULL,
        action VARCHAR(8) NOT NULL CHECK (action IN ('COLLECT','PAYOUT','REFUND')),
        channel VARCHAR(8) NOT NULL CHECK (channel IN ('MPESA','EMOLA')),
        phone VARCHAR(12) NOT NULL,
        amount_mzn NUMERIC(18,2) NOT NULL CHECK (amount_mzn > 0),
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        CONSTRAINT one_action_per_operation UNIQUE (operation_id, action))""",
    "CREATE INDEX IF NOT EXISTS idx_mm_phone ON mobile_money_sim(channel, phone)",
    """INSERT INTO exchange_rates (base_currency, quote_currency, rate) VALUES
        ('EUR','MZN',69.50000000), ('USD','MZN',63.90000000) ON CONFLICT DO NOTHING""",
    # v1.2 — rede interbancária com o Banco Parceiro (TCC + outbox)
    """CREATE TABLE IF NOT EXISTS interbank_transfers (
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
    )""",
    "CREATE INDEX IF NOT EXISTS idx_ib_user ON interbank_transfers(user_id, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_ib_status ON interbank_transfers(status)",
    # v1.3 — alta disponibilidade das regiões (failover automático)
    """CREATE TABLE IF NOT EXISTS ha_events (
    id        BIGSERIAL PRIMARY KEY,
    ts        TIMESTAMPTZ NOT NULL DEFAULT now(),
    region    VARCHAR(10) NOT NULL,
    event     VARCHAR(30) NOT NULL,   -- PRIMARY_LOST, FAILOVER, REPLICA_SYNCED, REDUNDANCY_LOST, SPLIT_BRAIN_FENCED...
    severity  VARCHAR(8)  NOT NULL,
    message   TEXT NOT NULL,
    details   JSONB
)""",
    "CREATE INDEX IF NOT EXISTS idx_ha_ts ON ha_events(ts DESC)",
    # v1.4 — terceira região (ÁFRICA, MZN)
    "ALTER TABLE users DROP CONSTRAINT IF EXISTS users_region_check",
    "ALTER TABLE users ADD CONSTRAINT users_region_check CHECK (region IN ('EUROPE','AMERICA','AFRICA'))",
    "ALTER TABLE transactions DROP CONSTRAINT IF EXISTS transactions_source_region_check",
    "ALTER TABLE transactions ADD CONSTRAINT transactions_source_region_check CHECK (source_region IN ('EUROPE','AMERICA','AFRICA'))",
    "ALTER TABLE transactions DROP CONSTRAINT IF EXISTS transactions_destination_region_check",
    "ALTER TABLE transactions ADD CONSTRAINT transactions_destination_region_check CHECK (destination_region IN ('EUROPE','AMERICA','AFRICA'))",
    "ALTER TABLE operations DROP CONSTRAINT IF EXISTS operations_region_check",
    "ALTER TABLE operations ADD CONSTRAINT operations_region_check CHECK (region IN ('EUROPE','AMERICA','AFRICA'))",
    "ALTER TABLE interbank_transfers DROP CONSTRAINT IF EXISTS interbank_transfers_region_check",
    "ALTER TABLE interbank_transfers ADD CONSTRAINT interbank_transfers_region_check CHECK (region IN ('EUROPE','AMERICA','AFRICA'))",
    """INSERT INTO exchange_rates (base_currency, quote_currency, rate) VALUES
        ('MZN','EUR',0.01438849), ('MZN','USD',0.01564945) ON CONFLICT DO NOTHING""",
]


def run() -> None:
    with pool.connection() as conn, conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(424242)")
        for sql in STATEMENTS:
            conn.execute(sql)
