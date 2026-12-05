"""Rede interbancária com o Banco Parceiro (sistema legado Java, HTTPS + XML).

ENVIO  GSB -> Parceiro  — padrão TCC (Try-Confirm-Cancel)
  O banco parceiro é um sistema EXTERNO: não partilha o coordenador 2PC do GSB, mas oferece uma
  reserva com prazo (TRY). Ordem dos passos, cada um gravado na BD do Nó 1 antes do seguinte:

    PENDING ─TRY (reserva no parceiro)─► PARTNER_RESERVED ─débito no nó regional─► BANK_DEBITED ─CONFIRM─► COMPLETED
       │ parceiro recusa (titular, AML,        │ saldo insuficiente / nó recusa          │ reserva expirou / cancelada
       │ cotação expirada)                     ▼                                         ▼
       ▼                                  CANCEL no parceiro ─► FAILED          estorno na conta ─► COMPENSATED
     FAILED                                                     (nada foi debitado)    (se falhar: COMPENSATION_PENDING)
  Se o parceiro estiver em baixo depois do débito, o CONFIRM é repetido pelo recovery até a reserva
  expirar; se expirar, a conta é estornada. Nunca há crédito no parceiro sem débito no GSB.

RECEPÇÃO  Parceiro -> GSB  — outbox do parceiro + mensagem assinada (HMAC-SHA256)
  O parceiro debita o seu cliente e entrega a mensagem ao Nó 1 (POST /api/interbank/inbound), repetindo
  até obter uma resposta definitiva:
    2xx -> aceite (COMPLETED, ou CREDIT_PENDING se o crédito ficar para o recovery)
    422 -> recusada (conta inexistente/bloqueada): o parceiro reembolsa o ordenante
    503 -> nó regional em baixo: o parceiro volta a tentar mais tarde (store-and-forward)
  Idempotência: chave = id da transferência no parceiro.

RECONCILIAÇÃO  compara o livro do GSB com o extracto do parceiro e calcula a posição líquida de
liquidação por moeda (o que cada banco deve ao outro). O relatório fica no NFS.
"""
from __future__ import annotations

import datetime as dt
import hmac
import json
import re
import threading
import time
import uuid
from decimal import ROUND_HALF_EVEN, Decimal
from hashlib import sha256

import gsb_nfs
from gsb_security import CENT, integrity_hash, operation_message, sha256_hex

from . import audit, config, legacy, regional
from .coordinator import parse_amount
from .db import fetch_all, fetch_one, out, pool
from .regional import NodeUnavailable, RegionalError

PARTNER_ACCOUNT_RE = re.compile(r"^PRT-[A-Z]{2}-\d{6}$")
MAX_TRANSFER = Decimal("100000")
FINAL = ("COMPLETED", "FAILED", "COMPENSATED", "REJECTED", "RETURNED")
_inflight: set[str] = set()
_lock = threading.Lock()


class InterbankError(Exception):
    def __init__(self, status: int, detail: str, data: dict | None = None):
        self.status, self.detail, self.data = status, detail, data or {}
        super().__init__(detail)


def _claim(tid: str) -> bool:
    with _lock:
        if tid in _inflight:
            return False
        _inflight.add(tid)
        return True


def _release(tid: str) -> None:
    with _lock:
        _inflight.discard(tid)


def get(tid: str) -> dict | None:
    return fetch_one("SELECT * FROM interbank_transfers WHERE id=%s", (tid,))


def _update(tid: str, status: str, **fields) -> None:
    sets, params = ["status=%s", "updated_at=now()"], [status]
    if status in FINAL:
        sets.append("completed_at=now()")
    for k, v in fields.items():
        sets.append(f"{k}=%s")
        params.append(v)
    with pool.connection() as conn:
        conn.execute(f"UPDATE interbank_transfers SET {', '.join(sets)} WHERE id=%s", (*params, tid))


def _note(tid: str, reason: str) -> None:
    with pool.connection() as conn:
        conn.execute("UPDATE interbank_transfers SET failure_reason=%s, recovery_attempts=recovery_attempts+1, "
                     "updated_at=now() WHERE id=%s", (reason, tid))


def _log(t: dict, action: str, **details) -> None:
    actor = {"sub": str(t["user_id"]), "role": "CLIENT"} if t.get("user_id") else {"sub": "partner-bank", "role": "SERVICE"}
    audit.log("INTERBANK", action, actor=actor, entity="interbank_transfer", entity_id=str(t["id"]),
              details={"direction": t["direction"], "account": t["account_number"],
                       "partner_account": t["partner_account"], "amount": str(t["amount"]),
                       "currency": t["currency"], **{k: str(v) for k, v in details.items()}})


def _message(t: dict) -> dict:
    return operation_message(operation_id=t["id"], type="WITHDRAWAL" if t["direction"] == "OUT" else "DEPOSIT",
                             account_number=t["account_number"], amount=t["total"], currency=t["currency"],
                             channel="PARTNER", external_amount=t["partner_amount"],
                             external_currency=t["partner_currency"], exchange_rate=t["exchange_rate"])


def _bank_apply(t: dict) -> dict:
    return regional.call(t["region"], "POST", "/internal/operations/apply", json={
        "operation_id": str(t["id"]), "message": _message(t), "integrity_hash": t["integrity_hash"],
        "provider_reference": t["partner_reference"], "phone_masked": t["partner_account"]})


# --------------------------------------------------------------------------- #
# Envio GSB -> Parceiro
# --------------------------------------------------------------------------- #
def _own_active_account(user: dict, account_number: str, ip: str | None) -> tuple[str, dict]:
    region = regional.region_of_account(account_number)
    if not region:
        raise InterbankError(404, "Conta de origem inexistente")
    try:
        acc = regional.call(region, "GET", f"/internal/accounts/{account_number}")
    except NodeUnavailable as exc:
        raise InterbankError(503, f"{exc}. Tente novamente mais tarde.")
    except RegionalError as exc:
        raise InterbankError(404 if exc.status == 404 else 502, "Conta inexistente" if exc.status == 404 else str(exc))
    if acc["user_id"] != user["id"]:
        audit.log("SECURITY", "INTERBANK_FROM_FOREIGN_ACCOUNT", actor=user, entity="account",
                  entity_id=account_number, ip=ip)
        raise InterbankError(403, "A conta de origem não lhe pertence")
    if acc["status"] != "ACTIVE":
        raise InterbankError(422, "A conta de origem está bloqueada")
    return region, acc


def _validate_common(account_number: str, partner_account: str, beneficiary: str, amount_raw) -> tuple[str, str, Decimal]:
    account_number = (account_number or "").strip().upper()
    partner_account = (partner_account or "").strip().upper()
    if not PARTNER_ACCOUNT_RE.match(partner_account):
        raise InterbankError(422, "Conta do banco parceiro inválida (formato PRT-PP-999999, ex.: PRT-MZ-500001)")
    if len((beneficiary or "").strip()) < 3:
        raise InterbankError(422, "Indique o nome do beneficiário (verificação do titular)")
    try:
        amount = parse_amount(amount_raw)
    except Exception as exc:  # TransferError
        raise InterbankError(422, getattr(exc, "detail", "Montante inválido"))
    if amount > MAX_TRANSFER:
        raise InterbankError(422, f"Montante acima do limite por transferência interbancária ({MAX_TRANSFER})")
    return account_number, partner_account, amount


def quote(user: dict, account_number: str, partner_account: str, beneficiary: str, amount_raw, ip=None) -> dict:
    account_number, partner_account, amount = _validate_common(account_number, partner_account, beneficiary, amount_raw)
    _region, acc = _own_active_account(user, account_number, ip)
    try:
        res = legacy.quote(partner_account, beneficiary.strip(), account_number, amount, acc["currency"])
    except legacy.LegacyUnavailable as exc:
        raise InterbankError(503, str(exc))
    except legacy.LegacyError as exc:
        raise InterbankError(exc.status if exc.status < 500 else 502, exc.message)
    q = res["response"]
    valid = q.get("valid") == "true"
    total = Decimal(q["totalDebit"]) if valid else None
    audit.log("INTERBANK", "QUOTE_REQUESTED", actor=user, entity="partner_account", entity_id=partner_account,
              details={"valid": valid, "name_check": q.get("nameCheck"), "amount": str(amount), "reason": q.get("reason")})
    return {
        "valid": valid, "reason": q.get("reason"), "name_check": q.get("nameCheck"), "holder_hint": q.get("holderHint"),
        "quote_id": q.get("quoteId"), "partner_account": partner_account, "beneficiary_name": beneficiary.strip(),
        "account_number": account_number, "amount": f"{amount:.2f}", "currency": acc["currency"],
        "partner_currency": q.get("partnerCurrency"), "rate": q.get("rate"), "credit_amount": q.get("creditAmount"),
        "fee": q.get("fee"), "fee_policy": q.get("feePolicy"), "total_debit": q.get("totalDebit"),
        "expires_at": q.get("expiresAt"), "expires_in_seconds": int(q.get("expiresInSeconds") or 0),
        "available": acc["available"],
        "sufficient_funds": bool(valid and Decimal(acc["available"]) >= total),
        "rate_source": "Tabela de câmbio do banco parceiro (demonstração)",
        "request_xml": res["request_xml"], "response_xml": res["response_xml"], "latency_ms": res["latency_ms"]}


def create_out(user: dict, account_number: str, quote_id: str, partner_account: str, beneficiary: str, amount_raw,
               idempotency_key: str, description: str | None, ip: str | None) -> tuple[dict, bool]:
    account_number, partner_account, amount = _validate_common(account_number, partner_account, beneficiary, amount_raw)
    key = (idempotency_key or "").strip()
    if not 8 <= len(key) <= 100:
        raise InterbankError(422, "idempotency_key obrigatória (8 a 100 caracteres)")
    existing = fetch_one("SELECT * FROM interbank_transfers WHERE idempotency_key=%s", (key,))
    if existing:
        if (existing["direction"] != "OUT" or str(existing["user_id"]) != user["id"]
                or existing["account_number"] != account_number or existing["partner_account"] != partner_account
                or existing["amount"] != amount):
            raise InterbankError(409, "idempotency_key já usada noutro pedido")
        return existing, True
    if not re.match(r"^Q-[0-9a-f]{8}$", quote_id or ""):
        raise InterbankError(422, "Cotação inválida — peça uma nova cotação")
    region, acc = _own_active_account(user, account_number, ip)

    tid = str(uuid.uuid4())
    with pool.connection() as conn:
        row = conn.execute(
            """INSERT INTO interbank_transfers (id, direction, idempotency_key, user_id, account_number, region,
               holder_name, partner_account, partner_holder, quote_id, amount, fee, total, currency, description, status)
               VALUES (%s,'OUT',%s,%s,%s,%s,%s,%s,%s,%s,%s,0,%s,%s,%s,'PENDING')
               ON CONFLICT (idempotency_key) DO NOTHING RETURNING id""",
            (tid, key, user["id"], account_number, region, user.get("name") or user.get("email", ""), partner_account, beneficiary.strip()[:120],
             quote_id, amount, amount, acc["currency"], (description or "")[:140] or None)).fetchone()
    if row is None:
        return fetch_one("SELECT * FROM interbank_transfers WHERE idempotency_key=%s", (key,)), True
    t = get(tid)
    _log(t, "OUT_REQUESTED", quote_id=quote_id, ip=ip)
    _claim(tid)
    try:
        _run_out(t, user.get("name") or user.get("email", ""))
    finally:
        _release(tid)
    return get(tid), False


def _run_out(t: dict, ordering_name: str) -> None:
    tid = str(t["id"])
    # 1. TRY — o parceiro valida e reserva o crédito
    try:
        res = legacy.try_credit(tid, t["quote_id"], t["partner_account"], t["amount"], t["currency"],
                                t["account_number"], ordering_name)
    except (legacy.LegacyUnavailable, legacy.LegacyError) as exc:
        _safe_cancel(tid, "TRY sem resposta válida")
        reason = f"{exc} — nada foi debitado"
        _update(tid, "FAILED", failure_reason=reason)
        _log(t, "OUT_FAILED", stage="TRY", reason=reason)
        return
    pt = res["response"]["transfer"]
    if res["response"].get("vote") != "READY":
        reason = f"Recusada pelo banco parceiro: {pt.get('reason')} — nada foi debitado"
        _update(tid, "FAILED", failure_reason=reason, partner_reference=pt.get("reference") or None)
        _log(t, "OUT_FAILED", stage="TRY", reason=pt.get("reason"))
        return
    fee, total = Decimal(pt["fee"]), Decimal(pt["total"])
    t.update(partner_reference=pt["reference"], partner_amount=Decimal(pt["amount"]), partner_currency=pt["currency"],
             exchange_rate=Decimal(pt["rate"]), fee=fee, total=total)
    t["integrity_hash"] = integrity_hash(_message(t))
    _update(tid, "PARTNER_RESERVED", partner_reference=t["partner_reference"], partner_amount=t["partner_amount"],
            partner_currency=t["partner_currency"], exchange_rate=t["exchange_rate"], fee=fee, total=total,
            name_check=pt.get("nameCheck") or None, integrity_hash=t["integrity_hash"],
            partner_expires_at=pt.get("expiresAt") or None, failure_reason=None)
    _log(t, "PARTNER_TRY_RESERVED", reference=t["partner_reference"], credit=f"{t['partner_amount']} {t['partner_currency']}",
         fee=str(fee), expires_at=pt.get("expiresAt"))
    t = get(tid)
    _debit_and_confirm(t)


def _debit_and_confirm(t: dict) -> None:
    tid = str(t["id"])
    # 2. Débito no nó regional (transacção ACID local)
    try:
        res = _bank_apply(t)
    except RegionalError as exc:
        _safe_cancel(tid, f"débito recusado: {exc.detail}")
        _update(tid, "FAILED", failure_reason=f"{exc.detail} — reserva no parceiro cancelada, nada foi debitado")
        _log(t, "OUT_FAILED", stage="DEBIT", reason=str(exc.detail))
        return
    except NodeUnavailable as exc:
        if exc.detail.startswith("Connect"):
            _safe_cancel(tid, "nó regional indisponível")
            _update(tid, "FAILED", failure_reason=f"{exc} — reserva no parceiro cancelada, nada foi debitado")
            _log(t, "OUT_FAILED", stage="DEBIT", reason=str(exc))
        else:   # resultado incerto: o recovery consulta o nó regional
            _note(tid, f"Débito com resultado incerto ({exc}); a verificar automaticamente.")
        return
    _update(tid, "BANK_DEBITED", balance_after=Decimal(res["balance_after"]))
    _log(t, "OUT_BANK_DEBITED", balance_after=res["balance_after"], total=str(t["total"]))
    _confirm(get(tid))


def _confirm(t: dict) -> None:
    tid = str(t["id"])
    # 3. CONFIRM — o parceiro aplica o crédito
    try:
        legacy.confirm(tid)
    except legacy.LegacyUnavailable as exc:
        _note(tid, f"Confirmação pendente no banco parceiro ({exc}); repetida automaticamente até "
                   f"{t.get('partner_expires_at') or 'a reserva expirar'}.")
        _log(t, "OUT_CONFIRM_PENDING", reason=str(exc))
        return
    except legacy.LegacyError as exc:   # 409: a reserva expirou ou foi cancelada -> compensar
        state = (exc.data.get("transfer") or {}).get("state", "?")
        _reverse(t, f"Banco parceiro não confirmou ({state}: {exc.message})")
        return
    _update(tid, "COMPLETED", failure_reason=None)
    _log(t, "OUT_COMPLETED", reference=t["partner_reference"], credit=f"{t['partner_amount']} {t['partner_currency']}")


def _reverse(t: dict, reason: str) -> None:
    tid = str(t["id"])
    try:
        res = regional.call(t["region"], "POST", f"/internal/operations/{tid}/reverse", json={"reason": reason[:200]})
        _update(tid, "COMPENSATED", balance_after=Decimal(res["balance_after"]),
                failure_reason=f"{reason}. Valor (incl. comissão) devolvido à conta.")
        _log(t, "OUT_COMPENSATED", reason=reason)
    except (NodeUnavailable, RegionalError) as exc:
        _update(tid, "COMPENSATION_PENDING", failure_reason=f"{reason}. Estorno pendente: {exc}")
        _log(t, "OUT_COMPENSATION_PENDING", reason=str(exc))


def _safe_cancel(tid: str, reason: str) -> None:
    try:
        legacy.cancel(tid, reason)
    except (legacy.LegacyUnavailable, legacy.LegacyError) as exc:
        print(f"[interbank] cancel {tid}: {exc} (a reserva expira sozinha no parceiro)")


# --------------------------------------------------------------------------- #
# Recepção Parceiro -> GSB
# --------------------------------------------------------------------------- #
def verify_signature(raw: bytes, timestamp: str | None, signature: str | None) -> None:
    if not config.INTERBANK_HMAC_SECRET:
        raise InterbankError(503, "Canal interbancário não configurado (INTERBANK_HMAC_SECRET)")
    try:
        ts = int(timestamp or "")
    except ValueError:
        raise InterbankError(401, "Cabeçalho X-Partner-Timestamp em falta ou inválido")
    if abs(time.time() - ts) > config.INTERBANK_MAX_SKEW:
        raise InterbankError(401, "Mensagem fora da janela temporal permitida (anti-replay)")
    expected = "sha256=" + hmac.new(config.INTERBANK_HMAC_SECRET.encode(), f"{ts}\n".encode() + raw, sha256).hexdigest()
    if not hmac.compare_digest(expected, signature or ""):
        raise InterbankError(401, "Assinatura HMAC-SHA256 inválida")


def _inbound_view(t: dict) -> tuple[int, dict]:
    code = {"COMPLETED": 200, "CREDIT_PENDING": 202, "COMPENSATION_PENDING": 202, "REJECTED": 422,
            "RETURNED": 422, "RECEIVED": 409}.get(t["status"], 409)
    body = {"status": t["status"], "gsb_reference": str(t["id"]), "credited_amount": f"{t['amount']:.2f}",
            "credited_currency": t["currency"], "exchange_rate": None if t["exchange_rate"] is None else str(t["exchange_rate"])}
    if t["status"] in ("REJECTED", "RETURNED", "RECEIVED"):
        body["detail"] = t["failure_reason"] or "Em processamento; tente novamente"
    return code, body


def receive_inbound(raw: bytes, timestamp: str | None, signature: str | None, ip: str | None) -> tuple[int, dict]:
    try:
        verify_signature(raw, timestamp, signature)
    except InterbankError as exc:
        audit.log("SECURITY", "INTERBANK_SIGNATURE_REJECTED", actor={"sub": "partner-bank", "role": "SERVICE"},
                  details={"reason": exc.detail}, ip=ip)
        raise
    try:
        p = json.loads(raw)
        pid = str(p["partner_transfer_id"]).strip()
        from_account, to_account = str(p["from_account"]).strip().upper(), str(p["to_account"]).strip().upper()
        partner_currency = str(p["currency"]).strip().upper()
        partner_amount = parse_amount(p["amount"])
    except Exception as exc:  # noqa: BLE001
        raise InterbankError(400, f"Mensagem interbancária inválida: {getattr(exc, 'detail', exc)}")
    if not re.match(r"^PRT-TX-[0-9A-F]{10}$", pid):
        raise InterbankError(400, "partner_transfer_id inválido")

    existing = fetch_one("SELECT * FROM interbank_transfers WHERE idempotency_key=%s", (pid,))
    if existing:
        return _inbound_view(existing)

    region = regional.region_of_account(to_account)
    reject = None
    acc = None
    if not region:
        reject = "Conta de destino inexistente no Global-Scale Bank"
    else:
        try:
            acc = regional.call(region, "GET", f"/internal/accounts/{to_account}")
        except NodeUnavailable as exc:   # o parceiro guarda na outbox e volta a tentar
            raise InterbankError(503, f"{exc}; tente novamente mais tarde")
        except RegionalError as exc:
            reject = "Conta de destino inexistente no Global-Scale Bank" if exc.status == 404 else str(exc.detail)
        if acc and acc["status"] != "ACTIVE":
            reject = "Conta de destino bloqueada no Global-Scale Bank"
    rate = None
    if reject is None:
        if partner_currency == acc["currency"]:
            rate = Decimal("1")
        else:
            try:
                rate = Decimal(regional.call(region, "GET", f"/internal/exchange-rates/{partner_currency}/{acc['currency']}")["rate"])
            except NodeUnavailable as exc:
                raise InterbankError(503, f"{exc}; tente novamente mais tarde")
            except RegionalError:
                reject = f"Moeda {partner_currency} não suportada para {acc['currency']}"
    amount = (partner_amount * rate).quantize(CENT, rounding=ROUND_HALF_EVEN) if rate else partner_amount
    if reject is None and amount <= 0:
        reject = "Montante convertido nulo"

    tid = str(uuid.uuid4())
    with pool.connection() as conn:
        row = conn.execute(
            """INSERT INTO interbank_transfers (id, direction, idempotency_key, user_id, account_number, region,
               holder_name, partner_account, partner_holder, partner_reference, amount, fee, total, currency,
               partner_amount, partner_currency, exchange_rate, description, status, failure_reason)
               VALUES (%s,'IN',%s,%s,%s,%s,%s,%s,%s,%s,%s,0,%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (idempotency_key) DO NOTHING RETURNING id""",
            (tid, pid, acc["user_id"] if acc else None, to_account, region, acc["holder_name"] if acc else None,
             from_account, str(p.get("from_holder", ""))[:120], pid, amount, amount,
             acc["currency"] if acc else partner_currency, partner_amount, partner_currency, rate,
             str(p.get("description") or "")[:140] or None, "REJECTED" if reject else "RECEIVED", reject)).fetchone()
    if row is None:
        return _inbound_view(fetch_one("SELECT * FROM interbank_transfers WHERE idempotency_key=%s", (pid,)))
    t = get(tid)
    if reject:
        _update(tid, "REJECTED", failure_reason=reject)
        _log(t, "IN_REJECTED", partner_transfer=pid, reason=reject)
        return _inbound_view(get(tid))
    t["integrity_hash"] = integrity_hash(_message(t))
    _update(tid, "RECEIVED", integrity_hash=t["integrity_hash"])
    _log(t, "IN_RECEIVED", partner_transfer=pid, partner_amount=f"{partner_amount} {partner_currency}",
         rate=str(rate), ip=ip)
    _claim(tid)
    try:
        _credit_in(get(tid))
    finally:
        _release(tid)
    return _inbound_view(get(tid))


def _credit_in(t: dict) -> None:
    tid = str(t["id"])
    try:
        res = _bank_apply(t)
    except RegionalError as exc:
        if t["status"] == "RECEIVED":   # ainda não respondemos ao parceiro: recusar (ele reembolsa)
            _update(tid, "REJECTED", failure_reason=f"Crédito recusado: {exc.detail}")
            _log(t, "IN_REJECTED", reason=str(exc.detail))
        else:                           # já tínhamos aceitado: devolver ao parceiro
            _return_to_partner(t, f"Crédito recusado: {exc.detail}")
        return
    except NodeUnavailable as exc:
        _update(tid, "CREDIT_PENDING", failure_reason=f"Crédito pendente: {exc}. Aplicado automaticamente quando o nó voltar.")
        _log(t, "IN_CREDIT_PENDING", reason=str(exc))
        return
    _update(tid, "COMPLETED", balance_after=Decimal(res["balance_after"]), failure_reason=None)
    _log(t, "IN_COMPLETED", balance_after=res["balance_after"])


def _return_to_partner(t: dict, reason: str) -> None:
    tid = str(t["id"])
    try:
        legacy.return_transfer(t["partner_reference"], reason)
        _update(tid, "RETURNED", failure_reason=f"{reason}. Devolvida ao banco parceiro.")
        _log(t, "IN_RETURNED", reason=reason)
    except (legacy.LegacyUnavailable, legacy.LegacyError) as exc:
        _update(tid, "COMPENSATION_PENDING", failure_reason=f"{reason}. Devolução ao parceiro pendente: {exc}")
        _log(t, "IN_RETURN_PENDING", reason=str(exc))


def simulate_inbound(admin: dict, from_account: str, to_account: str, amount_raw, description: str | None) -> dict:
    """Demonstração: um cliente do banco parceiro envia dinheiro para uma conta GSB (o Java inicia o envio)."""
    try:
        amount = parse_amount(amount_raw)
    except Exception as exc:  # noqa: BLE001
        raise InterbankError(422, getattr(exc, "detail", "Montante inválido"))
    try:
        res = legacy.send_from_partner(from_account.strip().upper(), to_account.strip().upper(), amount,
                                       (description or "").strip()[:140], token=admin["token"])
    except legacy.LegacyUnavailable as exc:
        raise InterbankError(503, str(exc))
    except legacy.LegacyError as exc:
        raise InterbankError(exc.status if exc.status < 500 else 502, exc.message)
    pt = res["response"]["transfer"]
    audit.log("INTERBANK", "PARTNER_SEND_SIMULATED", actor=admin, entity="partner_transfer", entity_id=pt["id"],
              details={"from": pt["partnerAccount"], "to": pt["gsbAccount"], "amount": pt["amount"],
                       "currency": pt["currency"], "partner_state": pt["state"]})
    gsb = fetch_one("SELECT * FROM interbank_transfers WHERE idempotency_key=%s", (pt["id"],))
    return {"partner_transfer": pt, "gsb_transfer": public_view(gsb) if gsb else None,
            "request_xml": res["request_xml"], "response_xml": res["response_xml"], "latency_ms": res["latency_ms"]}


# --------------------------------------------------------------------------- #
# Recuperação automática
# --------------------------------------------------------------------------- #
def recover_once() -> dict:
    stats = {"interbank_confirms": 0, "interbank_credits": 0, "interbank_compensations": 0, "interbank_resolved": 0}
    rows = fetch_all("""SELECT id FROM interbank_transfers WHERE status IN ('BANK_DEBITED','COMPENSATION_PENDING',
                        'CREDIT_PENDING') OR (status IN ('PENDING','PARTNER_RESERVED','RECEIVED')
                        AND updated_at < now() - interval '20 seconds')""")
    for row in rows:
        tid = str(row["id"])
        if not _claim(tid):
            continue
        try:
            t = get(tid)
            st = t["status"]
            if st == "BANK_DEBITED":
                stats["interbank_confirms"] += 1
                _confirm(t)
            elif st == "PARTNER_RESERVED":
                _resolve_reserved(t)
            elif st == "PENDING":
                _resolve_pending_out(t)
            elif st in ("CREDIT_PENDING", "RECEIVED"):
                stats["interbank_credits"] += 1
                _credit_in(t)
            elif st == "COMPENSATION_PENDING":
                stats["interbank_compensations"] += 1
                reason = (t["failure_reason"] or "").split(". ")[0]
                (_reverse if t["direction"] == "OUT" else _return_to_partner)(t, reason)
            if get(tid)["status"] in FINAL:
                stats["interbank_resolved"] += 1
        except Exception as exc:  # noqa: BLE001
            print(f"[interbank-recovery] {tid}: {exc}")
        finally:
            _release(tid)
    return stats


def _resolve_reserved(t: dict) -> None:
    """Reserva feita no parceiro mas sem resultado do débito registado (queda do Nó 1 / timeout)."""
    tid = str(t["id"])
    try:
        regional.call(t["region"], "GET", f"/internal/operations/{tid}")
    except RegionalError as exc:
        if exc.status == 404:
            _safe_cancel(tid, "débito nunca aplicado")
            _update(tid, "FAILED", failure_reason="Interrompida antes do débito; reserva no parceiro cancelada")
            _log(t, "OUT_FAILED", stage="RECOVERY", reason="sem débito")
        return
    except NodeUnavailable:
        return
    _update(tid, "BANK_DEBITED")
    _confirm(get(tid))


def _resolve_pending_out(t: dict) -> None:
    """TRY enviado mas sem resposta registada: cancelar no parceiro (cria tombstone se não existir)."""
    tid = str(t["id"])
    try:
        legacy.cancel(tid, "pedido interrompido antes da reserva")
    except legacy.LegacyUnavailable:
        return
    except legacy.LegacyError as exc:
        print(f"[interbank-recovery] cancel {tid}: {exc}")
        return
    _update(tid, "FAILED", failure_reason="Interrompida antes da reserva no parceiro; nada foi debitado")
    _log(t, "OUT_FAILED", stage="RECOVERY", reason="sem reserva")


# --------------------------------------------------------------------------- #
# Reconciliação e liquidação
# --------------------------------------------------------------------------- #
_EXPECTED = {   # estado no GSB -> estados aceitáveis no parceiro
    ("OUT", "COMPLETED"): {"CONFIRMED"},
    ("OUT", "FAILED"): {None, "REJECTED", "CANCELLED", "EXPIRED"},
    ("OUT", "COMPENSATED"): {None, "REJECTED", "CANCELLED", "EXPIRED"},
    ("IN", "COMPLETED"): {"DELIVERED"},
    ("IN", "CREDIT_PENDING"): {"DELIVERED"},
    ("IN", "REJECTED"): {"REFUNDED", "PENDING_DELIVERY"},
    ("IN", "RETURNED"): {"RETURNED"},
}


def reconcile(admin: dict) -> dict:
    try:
        stmt = legacy.statement()
    except (legacy.LegacyUnavailable, legacy.LegacyError) as exc:
        raise InterbankError(503, str(exc))
    partner = {p["id"]: p for p in stmt["transfers"]}
    rows = fetch_all("SELECT * FROM interbank_transfers ORDER BY created_at")
    items, seen = [], set()
    payable: dict[str, Decimal] = {}
    receivable: dict[str, Decimal] = {}
    for t in rows:
        pid = str(t["id"]) if t["direction"] == "OUT" else t["idempotency_key"]
        seen.add(pid)
        p = partner.get(pid)
        pstate = p["state"] if p else None
        expected = _EXPECTED.get((t["direction"], t["status"]))
        if expected is None:
            result, note = "IN_FLIGHT", "Em curso — a recuperação automática conclui-a"
        elif pstate not in expected:
            result, note = "MISMATCH", f"GSB {t['status']} mas parceiro {pstate or 'sem registo'}"
        elif t["status"] == "COMPLETED" and p and t["partner_amount"] is not None \
                and Decimal(p["amount"]) != t["partner_amount"]:
            result, note = "MISMATCH", f"Montante diferente: GSB {t['partner_amount']} vs parceiro {p['amount']}"
        else:
            result, note = "MATCHED", ""
        if t["direction"] == "OUT" and t["status"] == "COMPLETED":
            payable[t["currency"]] = payable.get(t["currency"], Decimal(0)) + t["total"]
        if t["direction"] == "IN" and t["status"] in ("COMPLETED", "CREDIT_PENDING"):
            receivable[t["partner_currency"]] = receivable.get(t["partner_currency"], Decimal(0)) + t["partner_amount"]
        items.append({"gsb_id": str(t["id"]), "partner_id": pid, "direction": t["direction"],
                      "account": t["account_number"], "partner_account": t["partner_account"],
                      "gsb_status": t["status"], "partner_state": pstate, "result": result, "note": note,
                      "amount": f"{t['total']:.2f} {t['currency']}",
                      "partner_amount": f"{t['partner_amount']:.2f} {t['partner_currency']}" if t["partner_amount"] is not None else None})
    for pid, p in partner.items():
        if pid in seen:
            continue
        if p["state"] in ("CONFIRMED", "DELIVERED"):
            result, note = "MISMATCH", "Movimento no parceiro sem registo no GSB"
        elif p["state"] in ("PENDING_DELIVERY", "HELD"):
            result, note = "IN_FLIGHT", "Na outbox / reserva activa no parceiro"
        else:
            result, note = "PARTNER_ONLY", "Sem movimento de dinheiro (recusada/cancelada/tombstone)"
        items.append({"gsb_id": None, "partner_id": pid, "direction": "OUT" if p["direction"] == "GSB_TO_PARTNER" else "IN",
                      "account": p.get("gsbAccount"), "partner_account": p.get("partnerAccount"), "gsb_status": None,
                      "partner_state": p["state"], "result": result, "note": note, "amount": None,
                      "partner_amount": f"{p['amount']} {p['currency']}" if p.get("currency") else None})
    currencies = sorted(set(payable) | set(receivable))
    settlement = [{"currency": c, "gsb_owes_partner": f"{payable.get(c, Decimal(0)):.2f}",
                   "partner_owes_gsb": f"{receivable.get(c, Decimal(0)):.2f}",
                   "net": f"{receivable.get(c, Decimal(0)) - payable.get(c, Decimal(0)):.2f}"} for c in currencies]
    summary = {k: sum(1 for i in items if i["result"] == k) for k in ("MATCHED", "MISMATCH", "IN_FLIGHT", "PARTNER_ONLY")}
    now = dt.datetime.now(dt.timezone.utc)
    report = {"report": "Reconciliação interbancária GSB ↔ Banco Parceiro", "generated_at": now.isoformat(),
              "generated_by": config.NODE_NAME, "summary": summary, "settlement": settlement,
              "partner_journal": stmt["journal"], "items": items}
    content = json.dumps(report, indent=2, ensure_ascii=False).encode()
    try:
        path = gsb_nfs.write_file("reports", f"reconciliacao-{now.strftime('%H%M%S')}.json", content)
    except OSError as exc:
        path = None
        report["nfs_error"] = str(exc)
    audit.log("INTERBANK", "RECONCILIATION", actor=admin, details={**summary, "nfs_path": path})
    return {**report, "nfs_path": path, "sha256": sha256_hex(content), "consistent": summary["MISMATCH"] == 0}


# --------------------------------------------------------------------------- #
# Consultas
# --------------------------------------------------------------------------- #
COLUMNS = """id, direction, account_number, region, holder_name, partner_account, partner_holder, partner_reference,
             name_check, amount, fee, total, currency, partner_amount, partner_currency, exchange_rate, description,
             status, balance_after, failure_reason, integrity_hash, created_at, completed_at, idempotency_key"""


def list_for_user(user_id: str) -> list[dict]:
    return out(fetch_all(f"SELECT {COLUMNS} FROM interbank_transfers WHERE user_id=%s ORDER BY created_at DESC LIMIT 200",
                         (user_id,)))


def list_all(limit: int = 300) -> list[dict]:
    return out(fetch_all(f"SELECT {COLUMNS}, user_id FROM interbank_transfers ORDER BY created_at DESC LIMIT %s",
                         (min(limit, 1000),)))


def stats() -> dict:
    return out(fetch_one("""SELECT count(*) AS total,
        count(*) FILTER (WHERE direction='OUT') AS sent, count(*) FILTER (WHERE direction='IN') AS received,
        count(*) FILTER (WHERE status='COMPLETED') AS completed,
        count(*) FILTER (WHERE status IN ('FAILED','REJECTED')) AS failed,
        count(*) FILTER (WHERE status IN ('COMPENSATED','RETURNED')) AS compensated,
        count(*) FILTER (WHERE status NOT IN ('COMPLETED','FAILED','REJECTED','COMPENSATED','RETURNED')) AS pending
        FROM interbank_transfers"""))


def public_view(t: dict) -> dict:
    data = out({k: v for k, v in t.items() if k not in ("quote_id",)})
    data["partner_bank"] = "Banco Parceiro (sistema legado Java)"
    return data
