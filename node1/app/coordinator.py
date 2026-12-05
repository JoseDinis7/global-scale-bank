"""Coordenador Two-Phase Commit (2PC) das transferências distribuídas.

Estados da transacção global (tabela transactions do Nó 1 — log durável):

  PENDING ─► PREPARING ─► COMMITTING ─► COMMITTED
      │           │
      └───────────┴─► ABORTING ─► ABORTED

Garantias:
* A decisão (COMMITTING ou ABORTING) é gravada na BD ANTES da fase 2
  (write-ahead) — após uma falha, o coordenador sabe sempre o que fazer.
* Fase 2 de COMMIT: primeiro o CRÉDITO no destino, só depois o DÉBITO na
  origem. Enquanto o crédito não for confirmado, o dinheiro da origem fica
  apenas RESERVADO (não debitado). Nunca existe débito sem crédito.
* Se um participante falhar ou votar NÃO na fase 1 -> ABORT em todos.
* Idempotência: idempotency_key única + operações de participante idempotentes.
* Recuperação: um processo em segundo plano retoma transacções COMMITTING /
  ABORTING e aplica "presumed abort" às que ficaram em PREPARING.
"""
from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation

import gsb_nfs
from gsb_security import CENT, integrity_hash, transaction_message

from . import audit, config, regional
from .db import fetch_all, fetch_one, out, pool
from .regional import NodeUnavailable, RegionalError

_inflight: set[str] = set()
_inflight_lock = threading.Lock()
_executor = ThreadPoolExecutor(max_workers=8, thread_name_prefix="2pc")


class TransferError(Exception):
    def __init__(self, status: int, detail: str):
        self.status, self.detail = status, detail
        super().__init__(detail)


# --------------------------------------------------------------------------- #
# Utilitários
# --------------------------------------------------------------------------- #
def _claim(tx_id: str) -> bool:
    with _inflight_lock:
        if tx_id in _inflight:
            return False
        _inflight.add(tx_id)
        return True


def _release(tx_id: str) -> None:
    with _inflight_lock:
        _inflight.discard(tx_id)


def parse_amount(value) -> Decimal:
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise TransferError(422, "Montante inválido")
    if not d.is_finite() or d <= 0:
        raise TransferError(422, "O montante deve ser superior a zero")
    if d.as_tuple().exponent < -2:
        raise TransferError(422, "O montante só pode ter 2 casas decimais")
    if d > Decimal("1000000"):
        raise TransferError(422, "Montante acima do limite por operação (1 000 000)")
    return d.quantize(CENT)


def _set_status(tx_id: str, status: str, reason: str | None = None, **extra) -> None:
    sets = ["status=%s", "updated_at=now()"]
    params: list = [status]
    if reason is not None:
        sets.append("failure_reason=%s")
        params.append(reason)
    if status in ("COMMITTING", "ABORTING"):
        sets.append("decided_at=COALESCE(decided_at, now())")
    if status in ("COMMITTED", "ABORTED"):
        sets.append("completed_at=now()")
    for k, v in extra.items():
        sets.append(f"{k}=%s")
        params.append(v)
    with pool.connection() as conn:
        conn.execute(f"UPDATE transactions SET {', '.join(sets)} WHERE id=%s", (*params, tx_id))


def _set_participant(tx_id: str, role: str, state: str, error: str | None = None) -> None:
    with pool.connection() as conn:
        conn.execute("UPDATE transaction_participants SET state=%s, last_error=%s, updated_at=now() "
                     "WHERE transaction_id=%s AND role=%s", (state, error, tx_id, role))


def get_transaction(tx_id: str) -> dict | None:
    tx = fetch_one("""SELECT t.*, u.full_name AS initiated_by_name, u.email AS initiated_by_email
                      FROM transactions t JOIN users u ON u.id = t.initiated_by WHERE t.id = %s""", (tx_id,))
    if tx:
        tx["participants"] = fetch_all("SELECT * FROM transaction_participants WHERE transaction_id=%s "
                                       "ORDER BY role DESC", (tx_id,))
    return tx


def _nfs_event(tx_id: str, action: str, **details) -> None:
    gsb_nfs.append_event("transactions", {"action": action, "transaction_id": tx_id, **details})


# --------------------------------------------------------------------------- #
# Entrada: pedido de transferência de um cliente
# --------------------------------------------------------------------------- #
def create_transfer(user: dict, source: str, destination: str, amount_raw, idempotency_key: str,
                    description: str | None, ip: str | None) -> tuple[dict, bool]:
    """Devolve (transacção, replay_idempotente)."""
    source, destination = source.strip().upper(), destination.strip().upper()
    amount = parse_amount(amount_raw)
    key = (idempotency_key or "").strip()
    if not 8 <= len(key) <= 100:
        raise TransferError(422, "idempotency_key obrigatória (8 a 100 caracteres)")
    if source == destination:
        raise TransferError(422, "A conta de destino tem de ser diferente da conta de origem")
    src_region, dst_region = regional.region_of_account(source), regional.region_of_account(destination)
    if not src_region:
        raise TransferError(404, "Conta de origem inexistente")
    if not dst_region:
        raise TransferError(404, "Conta de destino inexistente (prefixo desconhecido)")

    # 1) Idempotência: o mesmo pedido repetido devolve o resultado original
    existing = fetch_one("SELECT * FROM transactions WHERE idempotency_key=%s", (key,))
    if existing:
        same = (str(existing["initiated_by"]) == user["id"] and existing["source_account"] == source
                and existing["destination_account"] == destination and existing["amount"] == amount)
        if not same:
            raise TransferError(409, "idempotency_key já usada noutro pedido")
        audit.log("TRANSFER", "IDEMPOTENT_REPLAY", actor=user, entity="transaction",
                  entity_id=str(existing["id"]), ip=ip)
        return get_transaction(str(existing["id"])), True

    # 2) Conta de origem: existe? pertence ao cliente? activa? saldo?
    try:
        src = regional.call(src_region, "GET", f"/internal/accounts/{source}")
    except NodeUnavailable as exc:
        audit.log("TRANSFER", "REJECTED_SOURCE_NODE_DOWN", actor=user, details={"error": str(exc)}, ip=ip)
        raise TransferError(503, f"{exc}. Tente novamente mais tarde.")
    except RegionalError as exc:
        raise TransferError(404 if exc.status == 404 else 502, "Conta de origem inexistente"
                            if exc.status == 404 else f"Erro no nó de origem: {exc.detail}")
    if src["user_id"] != user["id"]:
        audit.log("SECURITY", "TRANSFER_FROM_FOREIGN_ACCOUNT", actor=user, entity="account",
                  entity_id=source, ip=ip)
        raise TransferError(403, "A conta de origem não lhe pertence")
    if src["status"] != "ACTIVE":
        raise TransferError(422, "A conta de origem está bloqueada")
    if Decimal(src["available"]) < amount:
        raise TransferError(422, "Saldo disponível insuficiente")

    # 3) Registo durável da transacção (a partir daqui todos os desfechos ficam registados)
    tx_id = str(uuid.uuid4())
    with pool.connection() as conn:
        row = conn.execute(
            """INSERT INTO transactions (id, idempotency_key, initiated_by, source_account, source_region,
               destination_account, destination_region, amount, source_currency, description, status)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'PENDING')
               ON CONFLICT (idempotency_key) DO NOTHING RETURNING id""",
            (tx_id, key, user["id"], source, src_region, destination, dst_region, amount,
             src["currency"], (description or "")[:140] or None)).fetchone()
    if row is None:   # pedido duplicado concorrente
        existing = fetch_one("SELECT id FROM transactions WHERE idempotency_key=%s", (key,))
        return get_transaction(str(existing["id"])), True
    audit.log("TRANSFER", "TRANSFER_REQUESTED", actor=user, entity="transaction", entity_id=tx_id, ip=ip,
              details={"source": source, "destination": destination, "amount": str(amount),
                       "currency": src["currency"]})

    _claim(tx_id)
    try:
        _execute_2pc(tx_id, src, src_region, destination, dst_region, amount, user)
    finally:
        _release(tx_id)
    return get_transaction(tx_id), False


def _abort_early(tx_id: str, reason: str, user: dict) -> None:
    _set_status(tx_id, "ABORTED", reason)
    audit.log("2PC", "TRANSACTION_ABORTED", actor=user, entity="transaction", entity_id=tx_id,
              details={"reason": reason, "phase": "validação"})
    _nfs_event(tx_id, "ABORTED", reason=reason)


def _execute_2pc(tx_id, src, src_region, destination, dst_region, amount, user) -> None:
    # Destino: existe? activo? nó disponível?
    try:
        dst = regional.call(dst_region, "GET", f"/internal/accounts/{destination}")
    except NodeUnavailable as exc:
        return _abort_early(tx_id, f"{exc} — destino inacessível, nenhum valor foi debitado", user)
    except RegionalError as exc:
        reason = "Conta de destino inexistente" if exc.status == 404 else f"Erro no destino: {exc.detail}"
        return _abort_early(tx_id, reason, user)
    if dst["status"] != "ACTIVE":
        return _abort_early(tx_id, "A conta de destino está bloqueada", user)

    # Câmbio (taxa simulada, obtida da BD do nó de origem)
    rate, is_demo = Decimal("1"), False
    if src["currency"] != dst["currency"]:
        try:
            r = regional.call(src_region, "GET", f"/internal/exchange-rates/{src['currency']}/{dst['currency']}")
            rate, is_demo = Decimal(r["rate"]), bool(r.get("is_demo", True))
        except (NodeUnavailable, RegionalError) as exc:
            return _abort_early(tx_id, f"Taxa de câmbio indisponível: {exc}", user)
    converted = (amount * rate).quantize(CENT, rounding=ROUND_HALF_EVEN)
    if converted <= 0:
        return _abort_early(tx_id, "Montante convertido nulo", user)

    message = transaction_message(
        transaction_id=tx_id, source_account=src["account_number"], destination_account=destination,
        amount=amount, source_currency=src["currency"], exchange_rate=rate,
        converted_amount=converted, destination_currency=dst["currency"])
    digest = integrity_hash(message)

    with pool.connection() as conn, conn.transaction():
        conn.execute("""UPDATE transactions SET destination_currency=%s, exchange_rate=%s, converted_amount=%s,
                        rate_is_demo=%s, integrity_hash=%s, status='PREPARING', updated_at=now() WHERE id=%s""",
                     (dst["currency"], rate, converted, is_demo, digest, tx_id))
        conn.execute("""INSERT INTO transaction_participants (transaction_id, role, node, region, account_number,
                        amount, currency) VALUES (%s,'DEBIT',%s,%s,%s,%s,%s), (%s,'CREDIT',%s,%s,%s,%s,%s)""",
                     (tx_id, config.REGIONS[src_region]["node"], src_region, src["account_number"], amount,
                      src["currency"], tx_id, config.REGIONS[dst_region]["node"], dst_region, destination,
                      converted, dst["currency"]))
    audit.log("2PC", "PHASE1_PREPARE_SENT", actor=user, entity="transaction", entity_id=tx_id,
              details={"sha256": digest, "participants": [src_region, dst_region]})

    # ---------------- FASE 1: PREPARE (em paralelo nos dois nós) ----------------
    def prepare(role: str, region: str):
        try:
            res = regional.call(region, "POST", "/internal/2pc/prepare",
                                json={"transaction_id": tx_id, "role": role, "message": message,
                                      "integrity_hash": digest})
            return role, ("PREPARED" if res["vote"] == "YES" else "REFUSED"), res.get("reason")
        except NodeUnavailable as exc:
            return role, "UNREACHABLE", str(exc)
        except RegionalError as exc:
            return role, "REFUSED", f"HTTP {exc.status}: {exc.detail}"

    futures = [_executor.submit(prepare, "DEBIT", src_region), _executor.submit(prepare, "CREDIT", dst_region)]
    votes = [f.result() for f in futures]
    for role, state, err in votes:
        _set_participant(tx_id, role, state, err)

    if all(state == "PREPARED" for _, state, _ in votes):
        # --------- DECISÃO GLOBAL = COMMIT (gravada antes da fase 2) ---------
        _set_status(tx_id, "COMMITTING")
        audit.log("2PC", "DECISION_COMMIT", actor=user, entity="transaction", entity_id=tx_id)
        _nfs_event(tx_id, "DECISION_COMMIT", sha256=digest)
        phase2_commit(tx_id)
    else:
        reasons = "; ".join(f"{role}: {err}" for role, state, err in votes if state != "PREPARED")
        _set_status(tx_id, "ABORTING", reasons)
        audit.log("2PC", "DECISION_ABORT", actor=user, entity="transaction", entity_id=tx_id,
                  details={"reasons": reasons})
        _nfs_event(tx_id, "DECISION_ABORT", reasons=reasons)
        phase2_abort(tx_id, reasons)


# --------------------------------------------------------------------------- #
# FASE 2
# --------------------------------------------------------------------------- #
def phase2_commit(tx_id: str) -> bool:
    parts = {p["role"]: p for p in fetch_all("SELECT * FROM transaction_participants WHERE transaction_id=%s",
                                             (tx_id,))}
    for role in ("CREDIT", "DEBIT"):           # crédito confirmado ANTES do débito
        p = parts[role]
        if p["state"] == "COMMITTED":
            continue
        try:
            regional.call(p["region"], "POST", "/internal/2pc/commit",
                          json={"transaction_id": tx_id, "role": role})
            _set_participant(tx_id, role, "COMMITTED")
        except (NodeUnavailable, RegionalError) as exc:
            _set_participant(tx_id, role, "PREPARED", f"COMMIT pendente: {exc}")
            with pool.connection() as conn:
                conn.execute("UPDATE transactions SET recovery_attempts = recovery_attempts + 1, updated_at=now(),"
                             " failure_reason=%s WHERE id=%s",
                             (f"Confirmação pendente no participante {role}: {exc}", tx_id))
            audit.log("2PC", "COMMIT_PENDING", entity="transaction", entity_id=tx_id,
                      details={"role": role, "error": str(exc)})
            return False                          # o recovery worker volta a tentar
    _set_status(tx_id, "COMMITTED")
    with pool.connection() as conn:
        conn.execute("UPDATE transactions SET failure_reason=NULL WHERE id=%s", (tx_id,))
    audit.log("2PC", "TRANSACTION_COMMITTED", entity="transaction", entity_id=tx_id)
    _nfs_event(tx_id, "COMMITTED")
    return True


def phase2_abort(tx_id: str, reason: str | None = None) -> bool:
    parts = fetch_all("SELECT * FROM transaction_participants WHERE transaction_id=%s", (tx_id,))
    done = True
    for p in parts:
        if p["state"] == "ABORTED":
            continue
        try:
            regional.call(p["region"], "POST", "/internal/2pc/abort",
                          json={"transaction_id": tx_id, "role": p["role"], "reason": reason})
            _set_participant(tx_id, p["role"], "ABORTED", p["last_error"])
        except (NodeUnavailable, RegionalError) as exc:
            done = False
            _set_participant(tx_id, p["role"], p["state"], f"ABORT pendente: {exc}")
    if done:
        _set_status(tx_id, "ABORTED")
        audit.log("2PC", "TRANSACTION_ABORTED", entity="transaction", entity_id=tx_id, details={"reason": reason})
        _nfs_event(tx_id, "ABORTED", reason=reason)
    return done


# --------------------------------------------------------------------------- #
# Recuperação automática (thread em segundo plano)
# --------------------------------------------------------------------------- #
def recover_once() -> dict:
    stats = {"presumed_abort": 0, "commit_retried": 0, "abort_retried": 0, "completed": 0}
    stale = fetch_all("""SELECT id FROM transactions WHERE status IN ('PENDING','PREPARING')
                         AND updated_at < now() - make_interval(secs => %s)""", (config.PRESUMED_ABORT_AFTER,))
    for row in stale:
        tx_id = str(row["id"])
        if not _claim(tx_id):
            continue
        try:
            reason = "Recuperação: coordenador interrompido antes da decisão (presumed abort)"
            _set_status(tx_id, "ABORTING", reason)
            audit.log("2PC", "RECOVERY_PRESUMED_ABORT", entity="transaction", entity_id=tx_id)
            stats["presumed_abort"] += 1
            stats["completed"] += phase2_abort(tx_id, reason)
        finally:
            _release(tx_id)
    for row in fetch_all("SELECT id, status, failure_reason FROM transactions "
                         "WHERE status IN ('COMMITTING','ABORTING')"):
        tx_id = str(row["id"])
        if not _claim(tx_id):
            continue
        try:
            if row["status"] == "COMMITTING":
                stats["commit_retried"] += 1
                ok = phase2_commit(tx_id)
                if ok:
                    audit.log("2PC", "RECOVERY_COMMIT_COMPLETED", entity="transaction", entity_id=tx_id)
            else:
                stats["abort_retried"] += 1
                ok = phase2_abort(tx_id, row["failure_reason"])
            stats["completed"] += ok
        finally:
            _release(tx_id)
    return stats


def recovery_loop(stop: threading.Event) -> None:
    while not stop.wait(config.RECOVERY_INTERVAL):
        try:
            recover_once()
        except Exception as exc:  # noqa: BLE001
            print(f"[recovery] erro: {exc}")

