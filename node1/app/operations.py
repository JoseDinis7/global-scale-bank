"""Depósitos e levantamentos — orquestração com o padrão SAGA.

Uma operação envolve um sistema EXTERNO (carteira M-Pesa/e-Mola, ou numerário) e a conta no nó
regional. O operador móvel não participa num 2PC (não tem fase PREPARE), por isso cada passo é uma
transacção local com uma COMPENSAÇÃO definida, e o estado da Saga é gravado na BD do Nó 1 antes e
depois de cada passo:

DEPÓSITO móvel :  PENDING ─COLLECT na carteira─► PROVIDER_CONFIRMED ─crédito na conta─► COMPLETED
                     │ operador recusa                    │ banco recusa (ex.: conta bloqueada)
                     ▼                                    ▼
                   FAILED                       REFUND na carteira ─► COMPENSATED
                                                (nó em baixo: o crédito é repetido até ser aplicado)

LEVANTAMENTO móvel: PENDING ─débito na conta─► BANK_DEBITED ─PAYOUT na carteira─► COMPLETED
                     │ saldo insuficiente               │ operador recusa/indisponível
                     ▼                                  ▼
                   FAILED                     estorno na conta ─► COMPENSATED

Numerário: só o passo bancário (o levantamento gera um código para o balcão/ATM).
Se uma compensação não puder ser feita de imediato -> COMPENSATION_PENDING (o recovery repete).
"""
from __future__ import annotations

import secrets
import threading
import uuid
from decimal import ROUND_HALF_EVEN, Decimal

import gsb_nfs
from gsb_security import CENT, integrity_hash, operation_message

from . import audit, config, mobile_money, regional
from .coordinator import parse_amount
from .db import fetch_all, fetch_one, out, pool
from .regional import NodeUnavailable, RegionalError

CHANNELS = {"CASH": "Numerário (balcão/ATM)", "MPESA": "M-Pesa", "EMOLA": "e-Mola"}
MAX_OPERATION = Decimal("100000")
_inflight: set[str] = set()
_lock = threading.Lock()


class OperationError(Exception):
    def __init__(self, status: int, detail: str):
        self.status, self.detail = status, detail
        super().__init__(detail)


def _claim(op_id: str) -> bool:
    with _lock:
        if op_id in _inflight:
            return False
        _inflight.add(op_id)
        return True


def _release(op_id: str) -> None:
    with _lock:
        _inflight.discard(op_id)


def _update(op_id: str, status: str, **fields) -> None:
    sets, params = ["status=%s", "updated_at=now()"], [status]
    if status in ("COMPLETED", "FAILED", "COMPENSATED"):
        sets.append("completed_at=now()")
    for k, v in fields.items():
        sets.append(f"{k}=%s")
        params.append(v)
    with pool.connection() as conn:
        conn.execute(f"UPDATE operations SET {', '.join(sets)} WHERE id=%s", (*params, op_id))


def get(op_id: str) -> dict | None:
    return fetch_one("SELECT * FROM operations WHERE id=%s", (op_id,))


def _message(op: dict) -> dict:
    return operation_message(operation_id=op["id"], type=op["type"], account_number=op["account_number"],
                             amount=op["amount"], currency=op["currency"], channel=op["channel"],
                             external_amount=op["external_amount"], external_currency=op["external_currency"],
                             exchange_rate=op["exchange_rate"])


def _log(op: dict, action: str, **details) -> None:
    audit.log("OPERATION", action, actor={"sub": str(op["user_id"]), "role": "CLIENT"}, entity="operation",
              entity_id=str(op["id"]), details={"type": op["type"], "channel": op["channel"],
                                                "amount": str(op["amount"]), **details})
    gsb_nfs.append_event("operations", {"action": action, "operation_id": str(op["id"]), **details})


# --------------------------------------------------------------------------- #
# Pedido do cliente
# --------------------------------------------------------------------------- #
def create(user: dict, account_number: str, op_type: str, channel: str, amount_raw, phone: str | None,
           idempotency_key: str, description: str | None, ip: str | None) -> tuple[dict, bool]:
    account_number = account_number.strip().upper()
    if op_type not in ("DEPOSIT", "WITHDRAWAL"):
        raise OperationError(422, "Tipo de operação inválido")
    if channel not in CHANNELS:
        raise OperationError(422, "Canal inválido (CASH, MPESA ou EMOLA)")
    try:
        amount = parse_amount(amount_raw)
    except Exception as exc:  # TransferError do coordenador
        raise OperationError(422, getattr(exc, "detail", "Montante inválido"))
    if amount > MAX_OPERATION:
        raise OperationError(422, f"Montante acima do limite por operação ({MAX_OPERATION})")
    key = (idempotency_key or "").strip()
    if not 8 <= len(key) <= 100:
        raise OperationError(422, "idempotency_key obrigatória (8 a 100 caracteres)")
    region = regional.region_of_account(account_number)
    if not region:
        raise OperationError(404, "Conta inexistente")

    existing = fetch_one("SELECT * FROM operations WHERE idempotency_key=%s", (key,))
    if existing:
        if (str(existing["user_id"]) != user["id"] or existing["account_number"] != account_number
                or existing["amount"] != amount or existing["type"] != op_type or existing["channel"] != channel):
            raise OperationError(409, "idempotency_key já usada noutro pedido")
        return get(str(existing["id"])), True

    if channel == "CASH":
        phone = None
    else:
        try:
            phone = mobile_money.normalize(channel, phone)
        except mobile_money.ProviderError as exc:
            raise OperationError(422, str(exc))

    try:
        acc = regional.call(region, "GET", f"/internal/accounts/{account_number}")
    except NodeUnavailable as exc:
        raise OperationError(503, f"{exc}. Tente novamente mais tarde.")
    except RegionalError as exc:
        raise OperationError(404 if exc.status == 404 else 502, "Conta inexistente" if exc.status == 404 else str(exc))
    if acc["user_id"] != user["id"]:
        audit.log("SECURITY", "OPERATION_ON_FOREIGN_ACCOUNT", actor=user, entity="account", entity_id=account_number,
                  ip=ip)
        raise OperationError(403, "A conta não lhe pertence")
    if acc["status"] != "ACTIVE":
        raise OperationError(422, "A conta está bloqueada")
    if op_type == "WITHDRAWAL" and Decimal(acc["available"]) < amount:
        raise OperationError(422, "Saldo disponível insuficiente")

    rate = ext_amount = ext_currency = None
    if channel != "CASH":   # carteiras móveis operam em meticais (MZN)
        if acc["currency"] == "MZN":
            r = {"rate": "1"}
        else:
            try:
                r = regional.call(region, "GET", f"/internal/exchange-rates/{acc['currency']}/MZN")
            except (NodeUnavailable, RegionalError) as exc:
                raise OperationError(503, f"Taxa de câmbio MZN indisponível: {exc}")
        rate = Decimal(r["rate"])
        ext_amount, ext_currency = (amount * rate).quantize(CENT, rounding=ROUND_HALF_EVEN), "MZN"
        if ext_amount > mobile_money.LIMIT_PER_OPERATION_MZN:
            raise OperationError(422, f"Equivale a {ext_amount} MZN: acima do limite da carteira "
                                      f"({mobile_money.LIMIT_PER_OPERATION_MZN} MZN, simulado)")

    op_id = str(uuid.uuid4())
    msg = operation_message(operation_id=op_id, type=op_type, account_number=account_number, amount=amount,
                            currency=acc["currency"], channel=channel, external_amount=ext_amount,
                            external_currency=ext_currency, exchange_rate=rate)
    with pool.connection() as conn:
        row = conn.execute(
            """INSERT INTO operations (id, idempotency_key, user_id, account_number, region, type, channel, phone,
               phone_masked, amount, currency, external_amount, external_currency, exchange_rate, rate_is_demo,
               description, status, integrity_hash)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'PENDING',%s)
               ON CONFLICT (idempotency_key) DO NOTHING RETURNING id""",
            (op_id, key, user["id"], account_number, region, op_type, channel, phone,
             mobile_money.mask(phone) if phone else None, amount, acc["currency"], ext_amount, ext_currency, rate,
             rate is not None, (description or "")[:140] or None, integrity_hash(msg))).fetchone()
    if row is None:
        return get(str(fetch_one("SELECT id FROM operations WHERE idempotency_key=%s", (key,))["id"])), True

    op = get(op_id)
    _log(op, f"{op_type}_REQUESTED", account=account_number, ip=ip)
    _claim(op_id)
    try:
        (_run_deposit if op_type == "DEPOSIT" else _run_withdrawal)(op)
    finally:
        _release(op_id)
    return get(op_id), False


# --------------------------------------------------------------------------- #
# Passos da Saga
# --------------------------------------------------------------------------- #
def _bank_apply(op: dict) -> dict:
    return regional.call(op["region"], "POST", "/internal/operations/apply", json={
        "operation_id": str(op["id"]), "message": _message(op), "integrity_hash": op["integrity_hash"],
        "provider_reference": op["provider_reference"], "phone_masked": op["phone_masked"]})


def _run_deposit(op: dict) -> None:
    if op["channel"] != "CASH":
        try:
            ref = mobile_money.collect(op["channel"], op["phone"], op["external_amount"], str(op["id"]))
        except (mobile_money.ProviderError, mobile_money.ProviderUnavailable) as exc:
            _update(str(op["id"]), "FAILED", failure_reason=str(exc))
            _log(op, "DEPOSIT_FAILED", reason=str(exc))
            return
        _update(str(op["id"]), "PROVIDER_CONFIRMED", provider_reference=ref)
        _log(op, "PROVIDER_COLLECT_CONFIRMED", reference=ref, amount_mzn=str(op["external_amount"]))
        op = get(str(op["id"]))
    _credit(op)


def _credit(op: dict) -> None:
    op_id = str(op["id"])
    try:
        res = _bank_apply(op)
        _update(op_id, "COMPLETED", balance_after=Decimal(res["balance_after"]), failure_reason=None)
        _log(op, "DEPOSIT_COMPLETED", balance_after=res["balance_after"])
    except RegionalError as exc:          # o banco recusou: compensar
        reason = f"Crédito recusado pelo {config.REGIONS[op['region']]['label']}: {exc.detail}"
        if op["channel"] == "CASH":
            _update(op_id, "FAILED", failure_reason=reason)
            _log(op, "DEPOSIT_FAILED", reason=reason)
        else:
            _refund(op, reason)
    except NodeUnavailable as exc:
        if op["channel"] == "CASH" and exc.detail.startswith("Connect"):
            _update(op_id, "FAILED", failure_reason=f"{exc} — depósito não efectuado")
            _log(op, "DEPOSIT_FAILED", reason=str(exc))
        else:
            # dinheiro já saiu da carteira: recuperação "para a frente" (o crédito é idempotente)
            with pool.connection() as conn:
                conn.execute("UPDATE operations SET failure_reason=%s, recovery_attempts=recovery_attempts+1, "
                             "updated_at=now() WHERE id=%s",
                             (f"Crédito pendente: {exc}. Será aplicado automaticamente quando o nó voltar.", op_id))
            _log(op, "DEPOSIT_CREDIT_PENDING", reason=str(exc))


def _refund(op: dict, reason: str) -> None:
    op_id = str(op["id"])
    try:
        ref = mobile_money.refund(op["channel"], op["phone"], op["external_amount"], op_id)
        _update(op_id, "COMPENSATED", compensation_reference=ref, failure_reason=f"{reason}. Valor devolvido à carteira.")
        _log(op, "DEPOSIT_COMPENSATED", reference=ref, reason=reason)
    except (mobile_money.ProviderError, mobile_money.ProviderUnavailable) as exc:
        _update(op_id, "COMPENSATION_PENDING", failure_reason=f"{reason}. Reembolso pendente: {exc}")
        _log(op, "COMPENSATION_PENDING", reason=str(exc))


def _run_withdrawal(op: dict) -> None:
    op_id = str(op["id"])
    try:
        res = _bank_apply(op)
    except RegionalError as exc:
        _update(op_id, "FAILED", failure_reason=str(exc.detail))
        _log(op, "WITHDRAWAL_FAILED", reason=str(exc.detail))
        return
    except NodeUnavailable as exc:
        if exc.detail.startswith("Connect"):     # o pedido nem chegou ao nó: nada foi debitado
            _update(op_id, "FAILED", failure_reason=f"{exc} — nada foi debitado")
            _log(op, "WITHDRAWAL_FAILED", reason=str(exc))
        else:                                    # resultado incerto: o recovery consulta o nó
            with pool.connection() as conn:
                conn.execute("UPDATE operations SET failure_reason=%s, updated_at=now() WHERE id=%s",
                             (f"Resultado incerto ({exc}); a verificar automaticamente.", op_id))
        return
    _update(op_id, "BANK_DEBITED", balance_after=Decimal(res["balance_after"]))
    _log(op, "WITHDRAWAL_BANK_DEBITED", balance_after=res["balance_after"])
    _payout(get(op_id))


def _payout(op: dict) -> None:
    op_id = str(op["id"])
    if op["channel"] == "CASH":
        code = f"LEV-{secrets.randbelow(10**8):08d}"
        _update(op_id, "COMPLETED", withdrawal_code=code, failure_reason=None)
        _log(op, "WITHDRAWAL_COMPLETED", withdrawal_code="LEV-********")
        return
    try:
        ref = mobile_money.payout(op["channel"], op["phone"], op["external_amount"], op_id)
        _update(op_id, "COMPLETED", provider_reference=ref, failure_reason=None)
        _log(op, "WITHDRAWAL_COMPLETED", reference=ref, amount_mzn=str(op["external_amount"]))
    except (mobile_money.ProviderError, mobile_money.ProviderUnavailable) as exc:
        _reverse(op, f"{mobile_money.PROVIDERS[op['channel']]['name']}: {exc}")


def _reverse(op: dict, reason: str) -> None:
    op_id = str(op["id"])
    try:
        res = regional.call(op["region"], "POST", f"/internal/operations/{op_id}/reverse", json={"reason": reason[:200]})
        _update(op_id, "COMPENSATED", balance_after=Decimal(res["balance_after"]),
                failure_reason=f"{reason}. Valor devolvido à conta (estorno).")
        _log(op, "WITHDRAWAL_COMPENSATED", reason=reason)
    except (NodeUnavailable, RegionalError) as exc:
        _update(op_id, "COMPENSATION_PENDING", failure_reason=f"{reason}. Estorno pendente: {exc}")
        _log(op, "COMPENSATION_PENDING", reason=str(exc))


# --------------------------------------------------------------------------- #
# Recuperação automática (chamada pelo recovery loop do coordenador)
# --------------------------------------------------------------------------- #
def recover_once() -> dict:
    stats = {"credits_retried": 0, "compensations_retried": 0, "payouts_retried": 0, "resolved": 0}
    rows = fetch_all("""SELECT id FROM operations WHERE status IN ('PROVIDER_CONFIRMED','COMPENSATION_PENDING',
                        'BANK_DEBITED') OR (status='PENDING' AND updated_at < now() - make_interval(secs => %s))""",
                     (config.PRESUMED_ABORT_AFTER,))
    for row in rows:
        op_id = str(row["id"])
        if not _claim(op_id):
            continue
        try:
            op = get(op_id)
            st = op["status"]
            if st == "PROVIDER_CONFIRMED":
                stats["credits_retried"] += 1
                _credit(op)
            elif st == "BANK_DEBITED":
                stats["payouts_retried"] += 1
                _payout(op)
            elif st == "COMPENSATION_PENDING":
                stats["compensations_retried"] += 1
                reason = (op["failure_reason"] or "").split(". ")[0]
                (_refund if op["type"] == "DEPOSIT" else _reverse)(op, reason)
            elif st == "PENDING":
                _resolve_pending(op)
            if get(op_id)["status"] in ("COMPLETED", "FAILED", "COMPENSATED"):
                stats["resolved"] += 1
        except Exception as exc:  # noqa: BLE001
            print(f"[operations-recovery] {op_id}: {exc}")
        finally:
            _release(op_id)
    return stats


def _resolve_pending(op: dict) -> None:
    """Operação interrompida (ex.: queda do Nó 1) antes de registar o resultado de um passo."""
    op_id = str(op["id"])
    if op["type"] == "DEPOSIT":
        ref = mobile_money.was_collected(op_id) if op["channel"] != "CASH" else None
        if op["channel"] != "CASH" and not ref:
            _update(op_id, "FAILED", failure_reason="Interrompida antes da cobrança na carteira; nada foi cobrado")
            return
        if ref:
            _update(op_id, "PROVIDER_CONFIRMED", provider_reference=ref)
        _credit(get(op_id))
        return
    try:
        regional.call(op["region"], "GET", f"/internal/operations/{op_id}")
    except RegionalError as exc:
        if exc.status == 404:
            _update(op_id, "FAILED", failure_reason="Interrompida antes do débito; nada foi debitado")
        return
    except NodeUnavailable:
        return
    _update(op_id, "BANK_DEBITED")
    _payout(get(op_id))


def list_for_user(user_id: str) -> list[dict]:
    return out(fetch_all("""SELECT id, account_number, type, channel, phone_masked, amount, currency, external_amount,
                            external_currency, exchange_rate, status, provider_reference, compensation_reference,
                            withdrawal_code, balance_after, failure_reason, created_at, completed_at
                            FROM operations WHERE user_id=%s ORDER BY created_at DESC LIMIT 200""", (user_id,)))


def public_view(op: dict) -> dict:
    data = out({k: v for k, v in op.items() if k != "phone"})
    data["channel_label"] = CHANNELS[op["channel"]]
    return data
