"""Migrações idempotentes aplicadas no arranque do nó regional.

Instalações novas já recebem estas estruturas via database/regional/01_schema.sql; este módulo
actualiza bases de dados criadas por versões anteriores sem perder dados (pode correr várias vezes).
"""
from .db import pool

STATEMENTS = [
    # v1.1 — depósitos e levantamentos
    "ALTER TABLE transactions DROP CONSTRAINT IF EXISTS transactions_type_check",
    "ALTER TABLE transactions ALTER COLUMN type TYPE VARCHAR(10)",
    "ALTER TABLE transactions ADD CONSTRAINT transactions_type_check "
    "CHECK (type IN ('DEBIT','CREDIT','DEPOSIT','WITHDRAWAL','REVERSAL'))",
    "ALTER TABLE transactions ALTER COLUMN counterparty_account TYPE VARCHAR(24)",
    """CREATE TABLE IF NOT EXISTS cash_operations (
        id UUID PRIMARY KEY,
        account_id UUID NOT NULL REFERENCES accounts(id),
        type VARCHAR(10) NOT NULL CHECK (type IN ('DEPOSIT','WITHDRAWAL')),
        channel VARCHAR(8) NOT NULL CHECK (channel IN ('CASH','MPESA','EMOLA','PARTNER')),
        amount NUMERIC(18,2) NOT NULL CHECK (amount > 0),
        currency CHAR(3) NOT NULL,
        external_amount NUMERIC(18,2), external_currency CHAR(3), exchange_rate NUMERIC(18,8),
        phone_masked VARCHAR(20), provider_reference VARCHAR(40),
        balance_after NUMERIC(18,2) NOT NULL,
        status VARCHAR(10) NOT NULL CHECK (status IN ('COMPLETED','REVERSED')),
        integrity_hash CHAR(64) NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        reversed_at TIMESTAMPTZ, reversal_reason TEXT)""",
    "CREATE INDEX IF NOT EXISTS idx_cashops_account ON cash_operations(account_id, created_at DESC)",
    """INSERT INTO exchange_rates (base_currency, quote_currency, rate) VALUES
        ('EUR','MZN',69.50000000), ('USD','MZN',63.90000000),
        ('MZN','EUR',0.01438849), ('MZN','USD',0.01564945)
       ON CONFLICT DO NOTHING""",
    # v1.2 — transferências interbancárias com o Banco Parceiro (canal PARTNER)
    "ALTER TABLE cash_operations DROP CONSTRAINT IF EXISTS cash_operations_channel_check",
    "ALTER TABLE cash_operations ADD CONSTRAINT cash_operations_channel_check "
    "CHECK (channel IN ('CASH','MPESA','EMOLA','PARTNER'))",
    # v1.4 — terceira região (ÁFRICA, MZN)
    "ALTER TABLE users DROP CONSTRAINT IF EXISTS users_region_check",
    "ALTER TABLE users ADD CONSTRAINT users_region_check CHECK (region IN ('EUROPE','AMERICA','AFRICA'))",
    "ALTER TABLE accounts DROP CONSTRAINT IF EXISTS accounts_region_check",
    "ALTER TABLE accounts ADD CONSTRAINT accounts_region_check CHECK (region IN ('EUROPE','AMERICA','AFRICA'))",
    "ALTER TABLE accounts DROP CONSTRAINT IF EXISTS accounts_currency_check",
    "ALTER TABLE accounts ADD CONSTRAINT accounts_currency_check CHECK (currency IN ('EUR','USD','MZN'))",
]


def run() -> None:
    with pool.connection() as conn, conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(424242)")   # evita duas migrações em simultâneo
        for sql in STATEMENTS:
            conn.execute(sql)
