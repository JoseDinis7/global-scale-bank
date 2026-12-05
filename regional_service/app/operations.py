"""Depósitos e levantamentos aplicados na conta regional (transacção local ACID).

O Nó 1 orquestra a operação (padrão Saga) e chama:
  apply()   -> credita (DEPOSIT) ou debita (WITHDRAWAL) a conta, uma única vez por operation_id
  reverse() -> compensação de um levantamento cujo envio para a carteira móvel falhou
"""
import json

from fastapi import HTTPException
from psycopg import errors

from gsb_security import money, verify_integrity

from . import audit
from .participant import CHAOS
from .db import pool

CHANNEL_LABEL = {"CASH": "Numerário", "MPESA": "M-Pesa", "EMOLA": "e-Mola", "PARTNER": "Banco Parceiro"}


def _describe(msg: dict, phone_masked: str | None) -> tuple[str, str]:
    channel = CHANNEL_LABEL[msg["channel"]]
    if msg["channel"] == "PARTNER":   # transferência interbancária: phone_masked transporta a conta do parceiro
        if msg["type"] == "DEPOSIT":
            desc = f"Transferência recebida do Banco Parceiro ({phone_masked}) — {msg['external_amount']} {msg['external_currency']}"
        else:
            desc = (f"Transferência para o Banco Parceiro ({phone_masked}) — {msg['external_amount']} "
                    f"{msg['external_currency']} @ {msg['exchange_rate']}, inclui comissão")
        return desc[:160], (phone_masked or "Banco Parceiro")[:24]
    counterparty = f"{channel} {phone_masked}" if phone_masked else channel
    if msg["type"] == "DEPOSIT":
        desc = f"Depósito via {channel}" if msg["channel"] != "CASH" else "Depósito em numerário (balcão/ATM)"
    else:
        desc = f"Levantamento para {channel}" if msg["channel"] != "CASH" else "Levantamento em numerário (balcão/ATM)"
    if msg.get("external_amount"):
        desc += f" — {msg['external_amount']} {msg['external_currency']} @ {msg['exchange_rate']}"
    return desc[:160], counterparty[:24]


def apply(op_id: str, msg: dict, received_hash: str, provider_reference: str | None,
          phone_masked: str | None, actor: dict) -> dict:
    if msg.get("operation_id") != op_id or not verify_integrity(msg, received_hash):
        audit.log("SECURITY", "INTEGRITY_FAILURE", actor=actor, entity="operation", entity_id=op_id)
        raise HTTPException(422, "Falha de integridade: o hash SHA-256 não corresponde à mensagem")
    amount = money(msg["amount"])
    if CHAOS["fail_operations"]:      # demonstração: nó indisponível a meio da Saga
        raise HTTPException(503, "Nó temporariamente indisponível (falha simulada em depósitos/levantamentos)")
    if CHAOS["refuse_operations"]:    # demonstração: o banco recusa depois de a carteira ter sido debitada
        raise HTTPException(422, "Operação recusada pelo nó regional (recusa simulada)")
    try:
        with pool.connection() as conn, conn.transaction():
            done = conn.execute("SELECT * FROM cash_operations WHERE id=%s", (op_id,)).fetchone()
            if done:   # repetição do pedido (idempotente)
                return {"state": done["status"], "balance_after": done["balance_after"], "idempotent": True}
            acc = conn.execute("SELECT * FROM accounts WHERE account_number=%s FOR UPDATE",
                               (msg["account_number"],)).fetchone()
            if acc is None:
                raise HTTPException(404, "Conta inexistente nesta região")
            if acc["status"] != "ACTIVE":
                raise HTTPException(422, "Conta bloqueada")
            if acc["currency"] != msg["currency"]:
                raise HTTPException(422, "Moeda incompatível com a conta")
            if msg["type"] == "WITHDRAWAL":
                if acc["balance"] - acc["reserved"] < amount:
                    raise HTTPException(422, "Saldo disponível insuficiente")
                row = conn.execute("UPDATE accounts SET balance = balance - %s, updated_at = now() WHERE id = %s "
                                   "RETURNING balance", (amount, acc["id"])).fetchone()
            else:
                row = conn.execute("UPDATE accounts SET balance = balance + %s, updated_at = now() WHERE id = %s "
                                   "RETURNING balance", (amount, acc["id"])).fetchone()
            desc, counterparty = _describe(msg, phone_masked)
            conn.execute(
                """INSERT INTO transactions (global_tx_id, account_id, type, amount, currency, balance_after,
                   counterparty_account, description, integrity_hash) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (op_id, acc["id"], msg["type"], amount, msg["currency"], row["balance"], counterparty, desc,
                 received_hash))
            conn.execute(
                """INSERT INTO cash_operations (id, account_id, type, channel, amount, currency, external_amount,
                   external_currency, exchange_rate, phone_masked, provider_reference, balance_after, status,
                   integrity_hash) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'COMPLETED',%s)""",
                (op_id, acc["id"], msg["type"], msg["channel"], amount, msg["currency"], msg.get("external_amount"),
                 msg.get("external_currency"), msg.get("exchange_rate"), phone_masked, provider_reference,
                 row["balance"], received_hash))
    except errors.UniqueViolation:
        return apply(op_id, msg, received_hash, provider_reference, phone_masked, actor)
    audit.log("OPERATION", f"{msg['type']}_{msg['channel']}", actor=actor, entity="operation", entity_id=op_id,
              details={"account": msg["account_number"], "amount": str(amount), "currency": msg["currency"],
                       "balance_after": str(row["balance"]), "provider_reference": provider_reference,
                       "sha256": received_hash, "message": json.dumps(msg)})
    return {"state": "COMPLETED", "balance_after": row["balance"]}


def reverse(op_id: str, reason: str, actor: dict) -> dict:
    """Compensação: devolve à conta um levantamento que não chegou à carteira móvel."""
    with pool.connection() as conn, conn.transaction():
        op = conn.execute("SELECT * FROM cash_operations WHERE id=%s FOR UPDATE", (op_id,)).fetchone()
        if op is None:
            raise HTTPException(404, "Operação desconhecida nesta região")
        if op["status"] == "REVERSED":
            return {"state": "REVERSED", "idempotent": True}
        if op["type"] != "WITHDRAWAL":
            raise HTTPException(409, "Só levantamentos podem ser estornados")
        row = conn.execute("UPDATE accounts SET balance = balance + %s, updated_at = now() WHERE id = %s "
                           "RETURNING balance", (op["amount"], op["account_id"])).fetchone()
        conn.execute(
            """INSERT INTO transactions (global_tx_id, account_id, type, amount, currency, balance_after,
               counterparty_account, description, integrity_hash) VALUES (%s,%s,'REVERSAL',%s,%s,%s,%s,%s,%s)""",
            (op_id, op["account_id"], op["amount"], op["currency"], row["balance"],
             f"{CHANNEL_LABEL[op['channel']]} {op['phone_masked'] or ''}".strip()[:24],
             f"Estorno: levantamento não concluído ({reason})"[:160], op["integrity_hash"]))
        conn.execute("UPDATE cash_operations SET status='REVERSED', reversed_at=now(), reversal_reason=%s "
                     "WHERE id=%s", (reason, op_id))
    audit.log("OPERATION", "WITHDRAWAL_REVERSED", actor=actor, entity="operation", entity_id=op_id,
              details={"amount": str(op["amount"]), "reason": reason, "balance_after": str(row["balance"])})
    return {"state": "REVERSED", "balance_after": row["balance"]}


def get(op_id: str) -> dict | None:
    with pool.connection() as conn:
        return conn.execute("SELECT * FROM cash_operations WHERE id=%s", (op_id,)).fetchone()

