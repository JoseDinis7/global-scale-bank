"""Participante do protocolo Two-Phase Commit (2PC).

PREPARE  -> valida a operação e garante que a consegue executar:
            DEBIT  : bloqueia a linha da conta (SELECT ... FOR UPDATE), confirma
                     saldo disponível (balance - reserved) e RESERVA o montante.
            CREDIT : confirma que a conta existe, está activa e tem a moeda certa.
            O estado PREPARED é gravado na BD (durável) antes de votar SIM.
COMMIT   -> aplica o movimento definitivo (débito ou crédito) e escreve o extracto.
ABORT    -> liberta a reserva. Se ainda não houve PREPARE grava um "tombstone"
            ABORTED para que um PREPARE atrasado nunca possa ser aceite.

Todas as operações são idempotentes: repetir PREPARE/COMMIT/ABORT com o mesmo
(transaction_id, role) devolve o mesmo resultado sem duplicar movimentos.
"""
import json
from decimal import Decimal

from fastapi import HTTPException
from psycopg import errors

from gsb_security import money, verify_integrity

from . import audit, config
from .db import pool

# Injecção de falhas para a demonstração laboratorial (controlado pelo administrador)
CHAOS = {"refuse_prepare": False, "fail_commit": False, "fail_operations": False, "refuse_operations": False}


def _role_view(role: str, msg: dict) -> tuple[str, Decimal, str, str]:
    if role == "DEBIT":
        return msg["source_account"], money(msg["amount"]), msg["source_currency"], msg["destination_account"]
    return (msg["destination_account"], money(msg["converted_amount"]),
            msg["destination_currency"], msg["source_account"])


def _check_integrity(tx_id: str, msg: dict, received_hash: str, actor: dict) -> None:
    if msg.get("transaction_id") != tx_id or not verify_integrity(msg, received_hash):
        audit.log("SECURITY", "INTEGRITY_FAILURE", actor=actor, entity="transaction", entity_id=tx_id,
                  details={"received_hash": received_hash})
        raise HTTPException(422, "Falha de integridade: o hash SHA-256 não corresponde à mensagem")


def prepare(tx_id: str, role: str, msg: dict, received_hash: str, actor: dict) -> dict:
    _check_integrity(tx_id, msg, received_hash, actor)
    account_number, amount, currency, counterparty = _role_view(role, msg)
    try:
        with pool.connection() as conn, conn.transaction():
            existing = conn.execute(
                "SELECT state, reason FROM transaction_participants WHERE global_tx_id=%s AND role=%s FOR UPDATE",
                (tx_id, role)).fetchone()
            if existing:   # repetição do PREPARE (idempotente)
                vote = "YES" if existing["state"] in ("PREPARED", "COMMITTED") else "NO"
                return {"vote": vote, "state": existing["state"], "reason": existing["reason"], "idempotent": True}

            acc = conn.execute("SELECT * FROM accounts WHERE account_number=%s FOR UPDATE",
                               (account_number,)).fetchone()
            reason = None
            if CHAOS["refuse_prepare"]:
                reason = "Falha simulada pelo administrador (refuse_prepare)"
            elif acc is None:
                reason = "Conta inexistente nesta região"
            elif acc["status"] != "ACTIVE":
                reason = "Conta bloqueada"
            elif acc["currency"] != currency:
                reason = f"Moeda incompatível ({acc['currency']} != {currency})"
            elif role == "DEBIT" and acc["balance"] - acc["reserved"] < amount:
                reason = "Saldo disponível insuficiente"

            state = "ABORTED" if reason else "PREPARED"
            if not reason and role == "DEBIT":
                conn.execute("UPDATE accounts SET reserved = reserved + %s, updated_at = now() WHERE id = %s",
                             (amount, acc["id"]))
            conn.execute(
                """INSERT INTO transaction_participants (global_tx_id, role, account_id, account_number,
                   amount, currency, counterparty, state, reason, integrity_hash, message, prepared_at, decided_at)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s, now(), CASE WHEN %s THEN now() END)""",
                (tx_id, role, acc["id"] if acc else None, account_number, amount, currency, counterparty,
                 state, reason, received_hash, json.dumps(msg), bool(reason)))
    except errors.UniqueViolation:
        return prepare(tx_id, role, msg, received_hash, actor)   # corrida rara: reler o estado gravado

    vote = "NO" if reason else "YES"
    audit.log("2PC", f"PREPARE_{role}_{vote}", actor=actor, entity="transaction", entity_id=tx_id,
              details={"account": account_number, "amount": str(amount), "currency": currency,
                       "reason": reason, "sha256": received_hash})
    return {"vote": vote, "state": state, "reason": reason}


def commit(tx_id: str, role: str, actor: dict) -> dict:
    if CHAOS["fail_commit"]:
        audit.log("2PC", f"COMMIT_{role}_SIMULATED_FAILURE", actor=actor, entity="transaction", entity_id=tx_id)
        raise HTTPException(503, "Nó temporariamente indisponível (falha simulada no COMMIT)")
    with pool.connection() as conn, conn.transaction():
        p = conn.execute("SELECT * FROM transaction_participants WHERE global_tx_id=%s AND role=%s FOR UPDATE",
                         (tx_id, role)).fetchone()
        if p is None:
            raise HTTPException(404, "Participante desconhecido para esta transacção")
        if p["state"] == "COMMITTED":
            return {"state": "COMMITTED", "idempotent": True}
        if p["state"] != "PREPARED":
            raise HTTPException(409, f"Não é possível confirmar: estado actual {p['state']}")
        if role == "DEBIT":
            row = conn.execute(
                """UPDATE accounts SET balance = balance - %s, reserved = reserved - %s, updated_at = now()
                   WHERE id = %s RETURNING balance""", (p["amount"], p["amount"], p["account_id"])).fetchone()
            desc = f"Transferência enviada para {p['counterparty']}"
        else:
            row = conn.execute(
                "UPDATE accounts SET balance = balance + %s, updated_at = now() WHERE id = %s RETURNING balance",
                (p["amount"], p["account_id"])).fetchone()
            m = p["message"] or {}
            desc = f"Transferência recebida de {p['counterparty']}"
            if m.get("source_currency") != m.get("destination_currency"):
                desc += f" ({m.get('amount')} {m.get('source_currency')} @ {m.get('exchange_rate')})"
        conn.execute(
            """INSERT INTO transactions (global_tx_id, account_id, type, amount, currency, balance_after,
               counterparty_account, description, integrity_hash) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (tx_id, p["account_id"], role, p["amount"], p["currency"], row["balance"],
             p["counterparty"], desc, p["integrity_hash"]))
        conn.execute("UPDATE transaction_participants SET state='COMMITTED', decided_at=now() "
                     "WHERE global_tx_id=%s AND role=%s", (tx_id, role))
    audit.log("2PC", f"COMMIT_{role}", actor=actor, entity="transaction", entity_id=tx_id,
              details={"account": p["account_number"], "amount": str(p["amount"]),
                       "balance_after": str(row["balance"])})
    return {"state": "COMMITTED", "balance_after": row["balance"]}


def abort(tx_id: str, role: str, actor: dict, reason: str | None = None) -> dict:
    with pool.connection() as conn, conn.transaction():
        p = conn.execute("SELECT * FROM transaction_participants WHERE global_tx_id=%s AND role=%s FOR UPDATE",
                         (tx_id, role)).fetchone()
        if p is None:
            conn.execute(
                """INSERT INTO transaction_participants (global_tx_id, role, state, reason, decided_at)
                   VALUES (%s,%s,'ABORTED',%s, now()) ON CONFLICT DO NOTHING""",
                (tx_id, role, reason or "ABORT recebido antes do PREPARE"))
            result = {"state": "ABORTED", "tombstone": True}
        elif p["state"] == "ABORTED":
            return {"state": "ABORTED", "idempotent": True}
        elif p["state"] == "COMMITTED":
            raise HTTPException(409, "Transacção já confirmada neste participante; ABORT impossível")
        else:
            if role == "DEBIT":
                conn.execute("UPDATE accounts SET reserved = reserved - %s, updated_at = now() WHERE id = %s",
                             (p["amount"], p["account_id"]))
            conn.execute("UPDATE transaction_participants SET state='ABORTED', decided_at=now(), "
                         "reason=COALESCE(reason, %s) WHERE global_tx_id=%s AND role=%s",
                         (reason or "Decisão global: ABORT", tx_id, role))
            result = {"state": "ABORTED", "released": str(p["amount"]) if role == "DEBIT" else None}
    audit.log("2PC", f"ABORT_{role}", actor=actor, entity="transaction", entity_id=tx_id,
              details={"reason": reason, **result})
    return result
