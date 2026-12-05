"""Monitorização contínua dos nós (heartbeat HTTPS a cada MONITOR_INTERVAL segundos).

Quando um componente muda de estado (UP <-> DOWN) é gerado um alerta na tabela
node_alerts, um registo de auditoria e uma linha no log partilhado do NFS.
"""
import datetime as dt
import threading

import gsb_nfs

from . import audit, config, regional
from .db import fetch_one, pool

STATUS: dict[str, dict] = {}
_lock = threading.Lock()


def _targets() -> dict[str, str]:
    t = {rep["node"]: rep["url"] + "/health" for info in config.REGIONS.values() for rep in info["replicas"]}
    t["legacy-java"] = config.LEGACY_URL + "/legacy/health"
    return t


def _record(name: str, up: bool, detail, latency: float) -> None:
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    status = "UP" if up else "DOWN"
    if up and isinstance(detail, dict) and detail.get("status") == "DEGRADED":
        status = "DEGRADED"
    with _lock:
        prev = STATUS.get(name, {}).get("status")
        STATUS[name] = {"node": name, "status": status, "latency_ms": round(latency, 1), "last_check": now,
                        "last_change": now if prev != status else STATUS.get(name, {}).get("last_change", now),
                        "detail": detail if up else None, "error": None if up else str(detail)}
    if prev is not None and prev != status:
        region = next((r for r, i in config.REGIONS.items() if name in {x["node"] for x in i["replicas"]}), None)
        others_up = region is not None and any(
            STATUS.get(x["node"], {}).get("status") == "UP" for x in config.REGIONS[region]["replicas"] if x["node"] != name)
        severity = "INFO" if status == "UP" else ("WARNING" if others_up else "CRITICAL")
        message = (f"{name} recuperou ({prev} → UP)" if status == "UP"
                   else f"{name} ficou indisponível ({prev} → {status}): {detail}"
                   + (" — a outra réplica da região continua a servir os pedidos (redundância)" if others_up
                      else (" — região sem réplicas disponíveis" if region else "")))
        try:
            with pool.connection() as conn:
                conn.execute("INSERT INTO node_alerts (node, severity, status, message) VALUES (%s,%s,%s,%s)",
                             (name, severity, status, message))
        except Exception as exc:  # noqa: BLE001
            print(f"[monitor] {exc}")
        audit.log("SYSTEM", f"NODE_{status}", entity="node", entity_id=name, details={"message": message})
        gsb_nfs.append_event("system", {"action": f"NODE_{status}", "target": name, "message": message})


def check_all() -> dict:
    for name, url in _targets().items():
        up, detail, latency = regional.health(url)
        _record(name, up, detail, latency)
    try:
        fetch_one("SELECT 1")
        _record("node1-db", True, {"status": "UP"}, 0)
    except Exception as exc:  # noqa: BLE001
        _record("node1-db", False, exc.__class__.__name__, 0)
    nfs = gsb_nfs.mount_info()
    _record("nfs-server", nfs["mounted"], nfs if nfs["mounted"] else "NFS não montado", 0)
    return snapshot()


def snapshot() -> dict:
    with _lock:
        return {k: dict(v) for k, v in STATUS.items()}


def is_up(node: str) -> bool:
    return STATUS.get(node, {}).get("status") in ("UP", "DEGRADED")


def monitor_loop(stop: threading.Event) -> None:
    while True:
        try:
            check_all()
        except Exception as exc:  # noqa: BLE001
            print(f"[monitor] erro: {exc}")
        if stop.wait(config.MONITOR_INTERVAL):
            return
