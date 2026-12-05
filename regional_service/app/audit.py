"""Auditoria regional: tabela audit_logs (hash SHA-256 encadeado) + ficheiro no NFS."""
import json
import threading

import gsb_nfs
from gsb_security import chain_hash

from . import config
from .db import pool

_lock = threading.Lock()


def log(category: str, action: str, *, actor: dict | None = None, entity: str | None = None,
        entity_id: str | None = None, details: dict | None = None) -> None:
    actor = actor or {}
    record = {"node": config.NODE_NAME, "category": category, "action": action,
              "actor_id": actor.get("sub"), "actor_role": actor.get("role"),
              "entity": entity, "entity_id": entity_id, "details": details or {}}
    try:
        # duas réplicas da aplicação escrevem na mesma BD: o encadeamento é serializado na própria BD
        with _lock, pool.connection() as conn, conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(770077)")
            prev = conn.execute("SELECT record_hash FROM audit_logs ORDER BY id DESC LIMIT 1").fetchone()
            prev_hash = prev["record_hash"] if prev else None
            h = chain_hash(prev_hash, record)
            conn.execute(
                """INSERT INTO audit_logs (node, category, action, actor_id, actor_role, entity,
                   entity_id, details, prev_hash, record_hash)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (record["node"], category, action, record["actor_id"], record["actor_role"],
                 entity, entity_id, json.dumps(record["details"], default=str), prev_hash, h))
    except Exception as exc:  # a auditoria nunca deve derrubar a operação bancária
        print(f"[audit] erro a gravar na BD: {exc}")
    gsb_nfs.append_event(category.lower(), record)
