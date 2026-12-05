"""Cliente mínimo do etcd v3 (API HTTP/JSON, TLS verificado pela CA) — quórum de 3 membros.

A liderança (instância PRIMÁRIA) de cada região é guardada em /gsb/regions/<REGIÃO>/leader com uma
ÉPOCA que aumenta a cada mudança. As escritas usam transacções compare-and-swap: só têm efeito se a
chave não mudou entretanto E se o etcd tiver quórum (2 de 3 membros). Sem quórum, nenhuma liderança
pode mudar — um nó isolado nunca se torna primário (protecção contra split-brain).
"""
from __future__ import annotations

import base64
import json
import ssl
import time

import httpx

from . import config

# TLS mútuo: o etcd só aceita clientes com certificado emitido pela CA do projecto
_ctx = ssl.create_default_context(cafile=config.CA_FILE)
_ctx.load_cert_chain(f"{config.CERT_DIR}/server.crt", f"{config.CERT_DIR}/server.key")
_client = httpx.Client(verify=_ctx, timeout=httpx.Timeout(3.0, connect=1.5))
_last_good = {"i": 0}


class EtcdUnavailable(Exception):
    """Sem quórum ou nenhum membro acessível."""


def _b64(s: str) -> str:
    return base64.b64encode(s.encode()).decode()


def _post(path: str, body: dict) -> dict:
    eps = config.ETCD_ENDPOINTS
    last = None
    for k in range(len(eps)):
        i = (_last_good["i"] + k) % len(eps)
        try:
            r = _client.post(eps[i] + path, json=body)
            if r.status_code == 200:
                _last_good["i"] = i
                return r.json()
            last = f"HTTP {r.status_code} {r.text[:120]}"
        except httpx.HTTPError as exc:
            last = exc.__class__.__name__
    raise EtcdUnavailable(f"etcd sem quórum/inacessível ({last})")


def leader_key(region: str) -> str:
    return f"/gsb/regions/{region}/leader"


def get(key: str) -> tuple[dict | None, int]:
    """Leitura LINEARIZÁVEL (exige quórum). Devolve (valor, mod_revision) — (None, 0) se não existir."""
    res = _post("/v3/kv/range", {"key": _b64(key)})
    kvs = res.get("kvs") or []
    if not kvs:
        return None, 0
    return json.loads(base64.b64decode(kvs[0]["value"])), int(kvs[0]["mod_revision"])


def cas(key: str, value: dict, expected_mod_revision: int) -> bool:
    """Grava `value` só se a chave ainda estiver na revisão esperada (0 = ainda não existe)."""
    compare = ({"key": _b64(key), "target": "CREATE", "create_revision": "0", "result": "EQUAL"}
               if expected_mod_revision == 0 else
               {"key": _b64(key), "target": "MOD", "mod_revision": str(expected_mod_revision), "result": "EQUAL"})
    res = _post("/v3/kv/txn", {"compare": [compare], "success": [
        {"request_put": {"key": _b64(key), "value": _b64(json.dumps(value))}}]})
    return bool(res.get("succeeded"))


def set_leader(region: str, primary: str, reason: str, expected_rev: int, epoch: int) -> bool:
    return cas(leader_key(region), {"primary": primary, "epoch": epoch, "reason": reason,
                                    "since": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, expected_rev)


def members() -> dict:
    """Estado de cada membro do quórum (consultado individualmente)."""
    out = {}
    for name, url in config.ETCD_MEMBERS.items():
        try:
            r = _client.get(url + "/health", timeout=1.5)
            out[name] = "UP" if r.status_code == 200 and r.json().get("health") == "true" else "SEM_QUORUM"
        except httpx.HTTPError:
            out[name] = "DOWN"
    up = sum(1 for v in out.values() if v == "UP")
    return {"members": out, "healthy": up, "quorum": up >= 2}
