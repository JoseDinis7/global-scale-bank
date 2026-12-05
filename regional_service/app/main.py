"""Serviço bancário REGIONAL (Nó 2 Europa / Nó 3 América).

Endpoints:
  /health                         público — estado do nó (sem dados privados)
  /api/...                        consultas com JWT do utilizador (CLIENT só vê o que é seu)
  /api/admin/...                  perfil ADMIN (ou SERVICE do Nó 1)
  /internal/...                   chamadas do coordenador (perfil SERVICE): 2PC, criação de contas
"""
import os
import socket
import threading
import time
from contextlib import asynccontextmanager
from decimal import Decimal

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from psycopg_pool import PoolTimeout
from pydantic import BaseModel, Field

import gsb_nfs
from gsb_security import money

from . import audit, config, ha, migrations, operations, participant
from .auth import current_claims, require
from .db import fetch_all, fetch_one, out, pool

STARTED = time.time()
STATS = {"requests": 0, "last_request_at": None, "ready": False}
_stop = threading.Event()


def _bootstrap() -> None:
    """Migrações quando houver uma primária disponível (a app arranca mesmo sem ela: é ela que o Nó 1
    usa para promover a réplica durante um failover)."""
    while not _stop.is_set():
        try:
            migrations.run()
            STATS["ready"] = True
            audit.log("SYSTEM", "NODE_STARTED", details={"region": config.REGION, "nfs": gsb_nfs.mount_info(),
                                                         "db_hosts": config.DB_HOSTS})
            return
        except Exception as exc:  # noqa: BLE001
            print(f"[arranque] sem BD primária ainda ({exc.__class__.__name__}); nova tentativa em 3 s")
            _stop.wait(3)


@asynccontextmanager
async def lifespan(_app):
    pool.open(wait=False)
    threading.Thread(target=_bootstrap, daemon=True, name="bootstrap").start()
    threading.Thread(target=ha.sync_loop, args=(_stop,), daemon=True, name="ha-sync").start()
    threading.Thread(target=ha.leader_loop, args=(_stop,), daemon=True, name="ha-leader").start()
    yield
    _stop.set()
    pool.close()


app = FastAPI(title=f"Global-Scale Bank — {config.NODE_NAME}", version="1.0.0", lifespan=lifespan,
              docs_url="/docs", openapi_url="/openapi.json")


@app.exception_handler(PoolTimeout)
@app.exception_handler(psycopg.OperationalError)
async def db_unavailable(_request: Request, exc: Exception):
    # sem BD primária acessível (failover em curso): 503 => o Nó 1 tenta a outra réplica / espera
    return JSONResponse(status_code=503, content={"detail": f"{config.NODE_NAME}: base de dados primária "
                                                            f"indisponível ({exc.__class__.__name__})"})


@app.exception_handler(psycopg.errors.ReadOnlySqlTransaction)
async def db_read_only(_request: Request, exc: Exception):
    return JSONResponse(status_code=503, content={"detail": f"{config.NODE_NAME}: instância em modo só-leitura"})


_WRITE_EXEMPT = ("/internal/ha", "/internal/chaos", "/internal/nfs")


@app.middleware("http")
async def fencing_by_quorum(request: Request, call_next):
    """Fencing: só escreve quem usa a BD registada como líder no quórum etcd (2 de 3)."""
    if request.method not in ("GET", "HEAD", "OPTIONS") and not request.url.path.startswith(_WRITE_EXEMPT):
        ok, why = ha.leader_ok()
        if not ok:
            return JSONResponse(status_code=503, content={"detail": f"{config.NODE_NAME}: escrita recusada — {why}"})
    return await call_next(request)


@app.middleware("http")
async def count_requests(request: Request, call_next):
    STATS["requests"] += 1
    STATS["last_request_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    response = await call_next(request)
    response.headers["X-GSB-Node"] = config.NODE_NAME
    response.headers["Strict-Transport-Security"] = "max-age=31536000"
    return response


ACCOUNT_COLUMNS = """a.id, a.account_number, a.user_id, a.region, a.currency, a.balance, a.reserved,
                     (a.balance - a.reserved) AS available, a.status, a.created_at, a.updated_at"""


def _account_or_404(number: str) -> dict:
    acc = fetch_one(f"SELECT {ACCOUNT_COLUMNS}, u.full_name AS holder_name, u.email AS holder_email "
                    "FROM accounts a JOIN users u ON u.id = a.user_id WHERE a.account_number = %s",
                    (number.upper(),))
    if not acc:
        raise HTTPException(404, "Conta inexistente nesta região")
    return acc


def _ensure_owner_or_admin(acc: dict, claims: dict) -> None:
    if claims["role"] in ("ADMIN", "SERVICE"):
        return
    if str(acc["user_id"]) != claims["sub"]:
        audit.log("SECURITY", "ACCESS_DENIED_OTHER_ACCOUNT", actor=claims, entity="account",
                  entity_id=acc["account_number"])
        raise HTTPException(403, "Não tem permissão para aceder a esta conta")


# --------------------------------------------------------------------------- #
# Estado do nó
# --------------------------------------------------------------------------- #
@app.get("/health")
def health():
    db_ok, ssl = False, None
    try:
        with pool.connection(timeout=2) as conn:
            ssl = conn.execute("SELECT ssl, version, cipher FROM pg_stat_ssl WHERE pid = pg_backend_pid()").fetchone()
            db_ok = True
    except Exception:  # noqa: BLE001
        pass
    topo = ha.status()
    return out({
        "node": config.NODE_NAME, "region": config.REGION, "currency": config.CURRENCY,
        "status": "UP" if db_ok else "DEGRADED", "hostname": socket.gethostname(),
        "ip": socket.gethostbyname(socket.gethostname()), "uptime_seconds": int(time.time() - STARTED),
        "requests": STATS["requests"], "last_request_at": STATS["last_request_at"],
        "database": {"ok": db_ok, "tls": ssl, "primary": topo["primary"]}, "nfs": gsb_nfs.mount_info(),
        "chaos": participant.CHAOS,
        "ha": {"primary": topo["primary"], "split_brain": topo["split_brain"],
               "leader": ha.LEADER.get("host"), "epoch": ha.LEADER.get("epoch"), "writes_allowed": ha.leader_ok()[0],
               "dbs": {d["host"]: d["role"] for d in topo["dbs"]}},
    })


# --------------------------------------------------------------------------- #
# Consultas com o JWT do próprio utilizador
# --------------------------------------------------------------------------- #
@app.get("/api/accounts/mine")
def my_accounts(claims: dict = Depends(require("CLIENT"))):
    rows = fetch_all(f"SELECT {ACCOUNT_COLUMNS} FROM accounts a WHERE a.user_id = %s ORDER BY a.created_at",
                     (claims["sub"],))
    return out(rows)


@app.get("/api/clients/me")
def my_profile(claims: dict = Depends(require("CLIENT"))):
    row = fetch_one("SELECT id, full_name, email, region, created_at FROM users WHERE id = %s", (claims["sub"],))
    if not row:
        raise HTTPException(404, "Perfil inexistente nesta região")
    return out(row)


@app.get("/api/accounts/{number}")
def get_account(number: str, claims: dict = Depends(current_claims)):
    acc = _account_or_404(number)
    _ensure_owner_or_admin(acc, claims)
    return out(acc)


@app.get("/api/accounts/{number}/movements")
def movements(number: str, limit: int = 100, claims: dict = Depends(current_claims)):
    acc = _account_or_404(number)
    _ensure_owner_or_admin(acc, claims)
    rows = fetch_all("""SELECT id, global_tx_id, type, amount, currency, balance_after, counterparty_account,
                        description, integrity_hash, created_at FROM transactions
                        WHERE account_id = %s ORDER BY created_at DESC, id DESC LIMIT %s""",
                     (acc["id"], min(limit, 500)))
    return out({"account": acc, "movements": rows})


# --------------------------------------------------------------------------- #
# Administração regional
# --------------------------------------------------------------------------- #
ADMIN = require("ADMIN", "SERVICE")


@app.get("/api/admin/accounts")
def admin_accounts(claims: dict = Depends(ADMIN)):
    return out(fetch_all(f"""SELECT {ACCOUNT_COLUMNS}, u.full_name AS holder_name, u.email AS holder_email
                            FROM accounts a JOIN users u ON u.id = a.user_id ORDER BY a.account_number"""))


@app.get("/api/admin/clients")
def admin_clients(claims: dict = Depends(ADMIN)):
    return out(fetch_all("""SELECT u.id, u.full_name, u.email, u.region, u.created_at,
                              a.account_number, a.currency, a.balance, a.status AS account_status
                            FROM users u LEFT JOIN accounts a ON a.user_id = u.id ORDER BY u.full_name"""))


@app.get("/api/admin/stats")
def admin_stats(claims: dict = Depends(ADMIN)):
    acc = fetch_one("""SELECT count(*) AS accounts, count(*) FILTER (WHERE status='BLOCKED') AS blocked,
                       COALESCE(sum(balance),0) AS total_balance, COALESCE(sum(reserved),0) AS total_reserved
                       FROM accounts""")
    users = fetch_one("SELECT count(*) AS clients FROM users")
    parts = fetch_all("SELECT state, count(*) AS n FROM transaction_participants GROUP BY state")
    moves = fetch_one("SELECT count(*) AS movements FROM transactions")
    cash = fetch_one("""SELECT count(*) FILTER (WHERE type='DEPOSIT' AND status='COMPLETED') AS deposits,
                        COALESCE(sum(amount) FILTER (WHERE type='DEPOSIT' AND status='COMPLETED'),0) AS deposits_total,
                        count(*) FILTER (WHERE type='WITHDRAWAL' AND status='COMPLETED') AS withdrawals,
                        COALESCE(sum(amount) FILTER (WHERE type='WITHDRAWAL' AND status='COMPLETED'),0) AS withdrawals_total
                        FROM cash_operations WHERE channel <> 'PARTNER'""")
    interbank = fetch_one("""SELECT count(*) FILTER (WHERE type='DEPOSIT' AND status='COMPLETED') AS interbank_in,
                        count(*) FILTER (WHERE type='WITHDRAWAL' AND status='COMPLETED') AS interbank_out
                        FROM cash_operations WHERE channel = 'PARTNER'""")
    return out({"node": config.NODE_NAME, "region": config.REGION, "currency": config.CURRENCY,
                **acc, **users, **moves, **cash, **interbank, "participants": {p["state"]: p["n"] for p in parts}})


@app.get("/api/admin/db-status")
def db_status(claims: dict = Depends(ADMIN)):
    info = fetch_one("""SELECT version() AS version, current_database() AS database,
                        pg_size_pretty(pg_database_size(current_database())) AS size,
                        (SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()) AS connections,
                        inet_server_addr()::text AS server_ip, now() AS server_time""")
    ssl = fetch_one("SELECT ssl, version AS tls_version, cipher FROM pg_stat_ssl WHERE pid = pg_backend_pid()")
    tables = fetch_all("""SELECT relname AS table, n_live_tup AS rows FROM pg_stat_user_tables ORDER BY relname""")
    prepared = fetch_one("SELECT count(*) AS n FROM transaction_participants WHERE state='PREPARED'")
    return out({"node": config.NODE_NAME, **info, "tls": ssl, "tables": tables,
                "participants_in_doubt": prepared["n"]})


@app.get("/api/admin/audit")
def regional_audit(limit: int = 100, claims: dict = Depends(ADMIN)):
    return out(fetch_all("SELECT * FROM audit_logs ORDER BY id DESC LIMIT %s", (min(limit, 500),)))


@app.get("/api/admin/participants")
def participants(state: str | None = None, claims: dict = Depends(ADMIN)):
    sql = "SELECT global_tx_id, role, account_number, amount, currency, state, reason, prepared_at, decided_at " \
          "FROM transaction_participants"
    params: tuple = ()
    if state:
        sql += " WHERE state = %s"
        params = (state.upper(),)
    return out(fetch_all(sql + " ORDER BY prepared_at DESC NULLS LAST LIMIT 200", params))


# --------------------------------------------------------------------------- #
# Endpoints internos — chamados pelo Nó 1 (perfil SERVICE)
# --------------------------------------------------------------------------- #
SERVICE = require("SERVICE")


class NewClient(BaseModel):
    user_id: str
    full_name: str = Field(min_length=3, max_length=120)
    email: str = Field(min_length=5, max_length=160)
    initial_deposit: Decimal = Field(default=Decimal("0"), ge=0, max_digits=16, decimal_places=2)


@app.post("/internal/clients", status_code=201)
def create_client(body: NewClient, claims: dict = Depends(SERVICE)):
    deposit = money(body.initial_deposit)
    with pool.connection() as conn, conn.transaction():
        conn.execute("INSERT INTO users (id, full_name, email, region) VALUES (%s,%s,%s,%s)",
                     (body.user_id, body.full_name, body.email.lower(), config.REGION))
        seq = conn.execute("SELECT nextval('account_number_seq') AS n").fetchone()["n"]
        number = f"{config.ACCOUNT_PREFIX}{config.ACCOUNT_BASE + seq}"
        acc = conn.execute(
            """INSERT INTO accounts (account_number, user_id, region, currency, balance)
               VALUES (%s,%s,%s,%s,%s) RETURNING id, account_number, currency, balance, status, created_at""",
            (number, body.user_id, config.REGION, config.CURRENCY, deposit)).fetchone()
        if deposit > 0:
            conn.execute("""INSERT INTO transactions (account_id, type, amount, currency, balance_after, description)
                            VALUES (%s,'DEPOSIT',%s,%s,%s,'Depósito inicial (abertura de conta)')""",
                         (acc["id"], deposit, config.CURRENCY, deposit))
    audit.log("ADMIN", "ACCOUNT_CREATED", actor=claims, entity="account", entity_id=number,
              details={"user_id": body.user_id, "initial_deposit": str(deposit)})
    return out(acc)


class ClientUpdate(BaseModel):
    full_name: str | None = Field(default=None, min_length=3, max_length=120)
    email: str | None = Field(default=None, min_length=5, max_length=160)


@app.patch("/internal/clients/{user_id}")
def update_client(user_id: str, body: ClientUpdate, claims: dict = Depends(SERVICE)):
    row = fetch_one("""UPDATE users SET full_name = COALESCE(%s, full_name), email = COALESCE(%s, email),
                       updated_at = now() WHERE id = %s RETURNING id, full_name, email""",
                    (body.full_name, body.email.lower() if body.email else None, user_id))
    if not row:
        raise HTTPException(404, "Cliente inexistente nesta região")
    audit.log("ADMIN", "CLIENT_UPDATED", actor=claims, entity="user", entity_id=user_id)
    return out(row)


class AccountUpdate(BaseModel):
    status: str = Field(pattern="^(ACTIVE|BLOCKED)$")


@app.patch("/internal/accounts/{number}")
def update_account(number: str, body: AccountUpdate, claims: dict = Depends(SERVICE)):
    row = fetch_one("UPDATE accounts SET status = %s, updated_at = now() WHERE account_number = %s "
                    "RETURNING account_number, status", (body.status, number.upper()))
    if not row:
        raise HTTPException(404, "Conta inexistente nesta região")
    audit.log("ADMIN", f"ACCOUNT_{body.status}", actor=claims, entity="account", entity_id=number)
    return out(row)


@app.get("/internal/accounts/{number}")
def lookup_account(number: str, claims: dict = Depends(SERVICE)):
    return out(_account_or_404(number))


@app.get("/internal/exchange-rates/{base}/{quote}")
def exchange_rate(base: str, quote: str, claims: dict = Depends(SERVICE)):
    row = fetch_one("SELECT * FROM exchange_rates WHERE base_currency=%s AND quote_currency=%s",
                    (base.upper(), quote.upper()))
    if not row:
        raise HTTPException(404, "Taxa de câmbio indisponível")
    return {**out(row), "rate": format(row["rate"], "f")}


class PreparePayload(BaseModel):
    transaction_id: str
    role: str = Field(pattern="^(DEBIT|CREDIT)$")
    message: dict
    integrity_hash: str = Field(min_length=64, max_length=64)


class DecisionPayload(BaseModel):
    transaction_id: str
    role: str = Field(pattern="^(DEBIT|CREDIT)$")
    reason: str | None = None


@app.post("/internal/2pc/prepare")
def tpc_prepare(body: PreparePayload, claims: dict = Depends(SERVICE)):
    return out(participant.prepare(body.transaction_id, body.role, body.message, body.integrity_hash, claims))


@app.post("/internal/2pc/commit")
def tpc_commit(body: DecisionPayload, claims: dict = Depends(SERVICE)):
    return out(participant.commit(body.transaction_id, body.role, claims))


@app.post("/internal/2pc/abort")
def tpc_abort(body: DecisionPayload, claims: dict = Depends(SERVICE)):
    return out(participant.abort(body.transaction_id, body.role, claims, body.reason))


@app.get("/internal/2pc/{tx_id}")
def tpc_status(tx_id: str, claims: dict = Depends(ADMIN)):
    return out(fetch_all("SELECT * FROM transaction_participants WHERE global_tx_id = %s", (tx_id,)))


class NfsRead(BaseModel):
    path: str


class OperationPayload(BaseModel):
    operation_id: str
    message: dict
    integrity_hash: str = Field(min_length=64, max_length=64)
    provider_reference: str | None = Field(default=None, max_length=40)
    phone_masked: str | None = Field(default=None, max_length=20)


class ReversePayload(BaseModel):
    reason: str = Field(max_length=200)


@app.post("/internal/operations/apply")
def operation_apply(body: OperationPayload, claims: dict = Depends(SERVICE)):
    """Depósito ou levantamento numa conta desta região (idempotente por operation_id)."""
    return out(operations.apply(body.operation_id, body.message, body.integrity_hash, body.provider_reference,
                                body.phone_masked, claims))


@app.post("/internal/operations/{op_id}/reverse")
def operation_reverse(op_id: str, body: ReversePayload, claims: dict = Depends(SERVICE)):
    return out(operations.reverse(op_id, body.reason, claims))


@app.get("/internal/operations/{op_id}")
def operation_get(op_id: str, claims: dict = Depends(ADMIN)):
    op = operations.get(op_id)
    if not op:
        raise HTTPException(404, "Operação desconhecida nesta região")
    return out(op)


@app.post("/internal/nfs/read")
def nfs_read(body: NfsRead, claims: dict = Depends(ADMIN)):
    """Prova DFS: lê, a partir DESTE nó, um ficheiro escrito noutro nó."""
    return gsb_nfs.describe_file(body.path)


class Chaos(BaseModel):
    refuse_prepare: bool = False
    fail_commit: bool = False
    fail_operations: bool = False
    refuse_operations: bool = False


class HaTarget(BaseModel):
    host: str = Field(min_length=3, max_length=60)


@app.get("/internal/ha/status")
def ha_status(claims: dict = Depends(ADMIN)):
    """Papel das duas instâncias PostgreSQL da região, vistas por esta aplicação."""
    return out(ha.status(max_age=0.5))


@app.post("/internal/ha/promote")
def ha_promote(body: HaTarget, claims: dict = Depends(SERVICE)):
    try:
        ev = ha.promote(body.host)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    threading.Thread(target=audit.log, args=("SYSTEM", "HA_PROMOTE"), daemon=True,
                     kwargs={"actor": claims, "entity": "database", "entity_id": body.host, "details": ev}).start()
    return ev


class HaSwitch(BaseModel):
    old: str = Field(min_length=3, max_length=60)
    new: str = Field(min_length=3, max_length=60)


@app.post("/internal/ha/switchover")
def ha_switchover(body: HaSwitch, claims: dict = Depends(SERVICE)):
    try:
        return ha.switchover(body.old, body.new)
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@app.post("/internal/ha/unfence")
def ha_unfence(body: HaTarget, claims: dict = Depends(SERVICE)):
    try:
        return ha.unfence(body.host)
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@app.post("/internal/ha/fence")
def ha_fence(body: HaTarget, claims: dict = Depends(SERVICE)):
    try:
        ev = ha.fence(body.host)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    threading.Thread(target=audit.log, args=("SYSTEM", "HA_FENCE"), daemon=True,
                     kwargs={"actor": claims, "entity": "database", "entity_id": body.host, "details": ev}).start()
    return ev


@app.post("/internal/chaos")
def set_chaos(body: Chaos, claims: dict = Depends(ADMIN)):
    participant.CHAOS.update(body.model_dump())
    audit.log("ADMIN", "CHAOS_MODE_CHANGED", actor=claims, details=participant.CHAOS)
    return participant.CHAOS


@app.get("/internal/whoami")
def whoami(claims: dict = Depends(current_claims)):
    """Mostra que este nó validou o JWT sozinho (útil nas demonstrações de segurança)."""
    return {"validated_by": config.NODE_NAME, "pid": os.getpid(), "claims": claims}
