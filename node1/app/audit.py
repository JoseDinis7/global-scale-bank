"""Registo centralizado de auditoria (Nó 1).

Cada registo é gravado:
  1. na tabela audit_logs da BD central, com hash SHA-256 encadeado
     (record_hash = SHA256(prev_hash | registo)) — permite detectar alterações;
  2. no NFS partilhado (audit/AAAA/MM/DD/node1-central-<categoria>.log).
"""
import json
import threading

import gsb_nfs
from gsb_security import chain_hash

from . import config
from .db import fetch_all, pool

_lock = threading.Lock()


def log(category: str, action: str, *, actor: dict | None = None, entity: str | None = None,
        entity_id: str | None = None, details: dict | None = None, ip: str | None = None) -> None:
    actor = actor or {}
    record = {"node": config.NODE_NAME, "category": category, "action": action,
              "actor_id": actor.get("sub") or actor.get("id"), "actor_role": actor.get("role"),
              "entity": entity, "entity_id": entity_id, "details": details or {}, "ip": ip}
    try:
        with _lock, pool.connection() as conn:
            prev = conn.execute("SELECT record_hash FROM audit_logs ORDER BY id DESC LIMIT 1").fetchone()
            prev_hash = prev["record_hash"] if prev else None
            conn.execute(
                """INSERT INTO audit_logs (node, category, action, actor_id, actor_role, entity, entity_id,
                   details, ip_address, prev_hash, record_hash) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (config.NODE_NAME, category, action, record["actor_id"], record["actor_role"], entity,
                 entity_id, json.dumps(record["details"], default=str), ip, prev_hash,
                 chain_hash(prev_hash, record)))
    except Exception as exc:
        print(f"[audit] erro a gravar na BD: {exc}")
    gsb_nfs.append_event(category.lower(), record)


def verify_chain() -> dict:
    """Recalcula toda a cadeia de hashes e indica o primeiro registo adulterado (se existir)."""
    rows = fetch_all("SELECT * FROM audit_logs ORDER BY id")
    prev = None
    for r in rows:
        record = {"node": r["node"], "category": r["category"], "action": r["action"],
                  "actor_id": r["actor_id"], "actor_role": r["actor_role"], "entity": r["entity"],
                  "entity_id": r["entity_id"], "details": r["details"], "ip": r["ip_address"]}
        if r["prev_hash"] != prev or chain_hash(prev, record) != r["record_hash"]:
            return {"valid": False, "checked": len(rows), "first_invalid_id": r["id"]}
        prev = r["record_hash"]
    return {"valid": True, "checked": len(rows), "last_hash": prev}
