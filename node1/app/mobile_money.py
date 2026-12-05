"""SIMULADOR das carteiras móveis M-Pesa e e-Mola.

IMPORTANTE: não comunica com os operadores reais (Vodacom M-Pesa / Movitel e-Mola). Integrar as APIs
reais exigiria contrato de comerciante, credenciais e certificação. Este módulo reproduz o comportamento
essencial para demonstrar o protocolo:

* validação do número por operador (M-Pesa: 84/85 · e-Mola: 86/87, 9 algarismos, +258 opcional);
* COLLECT (debitar a carteira), PAYOUT (creditar a carteira) e REFUND (devolver um COLLECT);
* saldo de cada carteira = 50 000 MZN iniciais + entradas - saídas (persistido na BD do Nó 1);
* idempotência: cada acção é única por (operation_id, action);
* números de teste para demonstrar falhas:
    terminados em 000 -> "número não registado no operador"
    terminados em 999 -> "serviço do operador indisponível"
"""
import re
import secrets
from decimal import Decimal

from psycopg import errors

from .db import fetch_one, pool

PROVIDERS = {
    "MPESA": {"name": "M-Pesa", "prefixes": ("84", "85"), "ref": "MP"},
    "EMOLA": {"name": "e-Mola", "prefixes": ("86", "87"), "ref": "EM"},
}
INITIAL_WALLET_MZN = Decimal("50000.00")
LIMIT_PER_OPERATION_MZN = Decimal("150000.00")


class ProviderError(Exception):
    """O operador recusou (número inválido/não registado, saldo insuficiente, limite)."""


class ProviderUnavailable(Exception):
    """O operador não respondeu."""


def normalize(channel: str, phone: str | None) -> str:
    info = PROVIDERS[channel]
    digits = re.sub(r"\D", "", phone or "")
    if digits.startswith("258") and len(digits) == 12:
        digits = digits[3:]
    if len(digits) != 9:
        raise ProviderError(f"Número {info['name']} inválido: use 9 algarismos (ex.: {info['prefixes'][0]}1234567)")
    if not digits.startswith(info["prefixes"]):
        raise ProviderError(f"O número {digits} não é {info['name']} (prefixos {' ou '.join(info['prefixes'])})")
    return digits


def mask(phone: str) -> str:
    return f"{phone[:2]}*****{phone[-2:]}"


def balance(channel: str, phone: str) -> Decimal:
    row = fetch_one("""SELECT COALESCE(sum(CASE WHEN action='COLLECT' THEN -amount_mzn ELSE amount_mzn END), 0) AS delta
                       FROM mobile_money_sim WHERE channel=%s AND phone=%s""", (channel, phone))
    return INITIAL_WALLET_MZN + row["delta"]


def _check_test_numbers(channel: str, phone: str) -> None:
    name = PROVIDERS[channel]["name"]
    if phone.endswith("999"):
        raise ProviderUnavailable(f"Serviço {name} temporariamente indisponível (simulado)")
    if phone.endswith("000"):
        raise ProviderError(f"Número {mask(phone)} não registado no {name} (simulado)")


def _record(channel: str, phone: str, amount: Decimal, op_id: str, action: str) -> str:
    """Grava a acção uma única vez por operação; repetições devolvem a referência original."""
    existing = fetch_one("SELECT reference FROM mobile_money_sim WHERE operation_id=%s AND action=%s",
                         (op_id, action))
    if existing:
        return existing["reference"]
    ref = f"{PROVIDERS[channel]['ref']}{action[0]}{secrets.token_hex(5).upper()}"
    try:
        with pool.connection() as conn:
            conn.execute("""INSERT INTO mobile_money_sim (reference, operation_id, action, channel, phone, amount_mzn)
                            VALUES (%s,%s,%s,%s,%s,%s)""", (ref, op_id, action, channel, phone, amount))
    except errors.UniqueViolation:
        return _record(channel, phone, amount, op_id, action)
    return ref


def collect(channel: str, phone: str, amount_mzn: Decimal, op_id: str) -> str:
    """Debita a carteira (depósito no banco a partir do M-Pesa/e-Mola)."""
    _check_test_numbers(channel, phone)
    if amount_mzn > LIMIT_PER_OPERATION_MZN:
        raise ProviderError(f"Acima do limite por operação da carteira ({LIMIT_PER_OPERATION_MZN} MZN, simulado)")
    existing = fetch_one("SELECT reference FROM mobile_money_sim WHERE operation_id=%s AND action='COLLECT'", (op_id,))
    if existing:
        return existing["reference"]
    ref = f"{PROVIDERS[channel]['ref']}C{secrets.token_hex(5).upper()}"
    with pool.connection() as conn, conn.transaction():
        # bloqueio por carteira: verificação de saldo + débito são atómicos
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"{channel}:{phone}",))
        row = conn.execute("""SELECT COALESCE(sum(CASE WHEN action='COLLECT' THEN -amount_mzn ELSE amount_mzn END), 0)
                              AS delta FROM mobile_money_sim WHERE channel=%s AND phone=%s""", (channel, phone)).fetchone()
        if INITIAL_WALLET_MZN + row["delta"] < amount_mzn:
            raise ProviderError(f"Saldo insuficiente na carteira {PROVIDERS[channel]['name']} (simulado)")
        conn.execute("""INSERT INTO mobile_money_sim (reference, operation_id, action, channel, phone, amount_mzn)
                        VALUES (%s,%s,'COLLECT',%s,%s,%s) ON CONFLICT (operation_id, action) DO NOTHING""",
                     (ref, op_id, channel, phone, amount_mzn))
    return was_collected(op_id)


def payout(channel: str, phone: str, amount_mzn: Decimal, op_id: str) -> str:
    """Credita a carteira (levantamento do banco para o M-Pesa/e-Mola)."""
    _check_test_numbers(channel, phone)
    if amount_mzn > LIMIT_PER_OPERATION_MZN:
        raise ProviderError(f"Acima do limite por operação da carteira ({LIMIT_PER_OPERATION_MZN} MZN, simulado)")
    return _record(channel, phone, amount_mzn, op_id, "PAYOUT")


def refund(channel: str, phone: str, amount_mzn: Decimal, op_id: str) -> str:
    """Compensação: devolve à carteira um COLLECT cujo crédito no banco foi recusado."""
    return _record(channel, phone, amount_mzn, op_id, "REFUND")


def was_collected(op_id: str) -> str | None:
    row = fetch_one("SELECT reference FROM mobile_money_sim WHERE operation_id=%s AND action='COLLECT'", (op_id,))
    return row["reference"] if row else None
