"""NÓ 1 — Servidor Central / Coordenador do Global-Scale Bank.

API Gateway (HTTPS), autenticação JWT, coordenação 2PC, administração,
auditoria centralizada, monitorização dos nós e servidor do frontend.
"""
import socket
import threading
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

import gsb_nfs

from . import audit, config, coordinator, ha, interbank, migrations, monitor, operations
from .db import fetch_one, pool
from .routes_admin import router as admin_router
from .routes_auth import router as auth_router
from .routes_client import router as client_router
from .routes_interbank import router as interbank_router

STARTED = time.time()
STATS = {"requests": 0}
_stop = threading.Event()


@asynccontextmanager
async def lifespan(_app):
    pool.open(wait=True, timeout=90)
    migrations.run()
    audit.log("SYSTEM", "NODE_STARTED", details={"nfs": gsb_nfs.mount_info()})
    # Recuperação imediata no arranque (transacções interrompidas por uma falha anterior)
    try:
        stats = {**coordinator.recover_once(), **operations.recover_once(), **interbank.recover_once()}
        if any(stats.values()):
            audit.log("2PC", "STARTUP_RECOVERY", details=stats)
    except Exception as exc:  # noqa: BLE001
        print(f"[startup-recovery] {exc}")
    threading.Thread(target=_recovery_loop, daemon=True, name="recovery").start()
    threading.Thread(target=monitor.monitor_loop, args=(_stop,), daemon=True, name="monitor").start()
    threading.Thread(target=ha.ha_loop, args=(_stop,), daemon=True, name="ha-failover").start()
    yield
    _stop.set()
    pool.close()


def _recovery_loop() -> None:
    """Recuperação periódica: 2PC, Sagas (depósitos/levantamentos) e TCC/outbox (rede interbancária)."""
    while not _stop.wait(config.RECOVERY_INTERVAL):
        for fn in (coordinator.recover_once, operations.recover_once, interbank.recover_once):
            try:
                fn()
            except Exception as exc:  # noqa: BLE001
                print(f"[recovery] {fn.__module__}: {exc}")


app = FastAPI(
    title="Global-Scale Bank — Nó 1 (Coordenador)",
    description="API Gateway, autenticação JWT, coordenador 2PC e administração.",
    version="1.0.0", lifespan=lifespan, docs_url="/api/docs", openapi_url="/api/openapi.json",
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    STATS["requests"] += 1
    response = await call_next(request)
    response.headers["X-GSB-Node"] = config.NODE_NAME
    response.headers["Strict-Transport-Security"] = "max-age=31536000"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.exception_handler(Exception)
async def unhandled(_request: Request, exc: Exception):
    print(f"[erro] {exc.__class__.__name__}: {exc}")
    return JSONResponse(status_code=500, content={"detail": "Erro interno no Nó 1"})


@app.get("/api/health", tags=["Estado"])
def health():
    db_ok = True
    try:
        fetch_one("SELECT 1")
    except Exception:  # noqa: BLE001
        db_ok = False
    return {"node": config.NODE_NAME, "role": "COORDINATOR", "status": "UP" if db_ok else "DEGRADED",
            "hostname": socket.gethostname(), "ip": socket.gethostbyname(socket.gethostname()),
            "uptime_seconds": int(time.time() - STARTED), "requests": STATS["requests"],
            "database": {"ok": db_ok}, "nfs": gsb_nfs.mount_info(),
            "cluster": {k: v["status"] for k, v in monitor.snapshot().items()}}


app.include_router(auth_router)
app.include_router(client_router)
app.include_router(admin_router)
app.include_router(interbank_router)


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(f"{config.FRONTEND_DIR}/index.html")


app.mount("/", StaticFiles(directory=config.FRONTEND_DIR, html=True), name="frontend")
