"""API de administração (perfil ADMIN)."""
import datetime as dt
import json
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

import gsb_nfs
from gsb_security import hash_password, sha256_hex

from . import audit, config, coordinator, ha, interbank, legacy, monitor, operations, regional
from .auth import client_ip, require_admin
from .db import fetch_all, fetch_one, out, pool
from .routes_auth import EMAIL_RE, create_client, validate_password_strength

router = APIRouter(prefix="/api/admin", tags=["Administração"])
PENDING = ("PENDING", "PREPARING", "COMMITTING", "ABORTING")


def _each_region(path: str, token: str, params=None) -> tuple[dict, list[str]]:
    """Consulta os dois nós regionais; um nó em baixo não impede a resposta (degradação parcial)."""
    results, down = {}, []
    for region in config.REGIONS:
        try:
            results[region] = regional.call(region, "GET", path, token=token, params=params)
        except (regional.NodeUnavailable, regional.RegionalError) as exc:
            down.append(f"{config.REGIONS[region]['label']}: {exc}")
    return results, down


@router.get("/dashboard")
def dashboard(admin: dict = Depends(require_admin)):
    stats, down = _each_region("/api/admin/stats", admin["token"])
    clients = fetch_one("SELECT count(*) AS n FROM users WHERE role='CLIENT'")["n"]
    tx = fetch_one(f"""SELECT count(*) AS total,
        count(*) FILTER (WHERE status='COMMITTED') AS committed,
        count(*) FILTER (WHERE status='ABORTED') AS aborted,
        count(*) FILTER (WHERE status IN {PENDING}) AS pending,
        count(*) FILTER (WHERE source_region <> destination_region) AS cross_region
        FROM transactions""")
    volume = fetch_all("""SELECT source_currency AS currency, count(*) AS n, sum(amount) AS total
                          FROM transactions WHERE status='COMMITTED' GROUP BY source_currency""")
    daily = fetch_all("""SELECT to_char(date_trunc('day', created_at), 'YYYY-MM-DD') AS day, status, count(*) AS n
                         FROM transactions WHERE created_at > now() - interval '14 days'
                         GROUP BY 1, 2 ORDER BY 1""")
    alerts = fetch_all("SELECT * FROM node_alerts ORDER BY ts DESC LIMIT 5")
    ops = fetch_one("""SELECT count(*) AS total,
        count(*) FILTER (WHERE type='DEPOSIT' AND status='COMPLETED') AS deposits,
        count(*) FILTER (WHERE type='WITHDRAWAL' AND status='COMPLETED') AS withdrawals,
        count(*) FILTER (WHERE channel<>'CASH' AND status='COMPLETED') AS mobile,
        count(*) FILTER (WHERE status IN ('FAILED','COMPENSATED')) AS rejected,
        count(*) FILTER (WHERE status IN ('PENDING','PROVIDER_CONFIRMED','BANK_DEBITED','COMPENSATION_PENDING'))
            AS pending FROM operations""")
    return out({"clients": clients, "accounts": sum(s["accounts"] for s in stats.values()),
                "regions": stats, "transactions": tx, "volume": volume, "daily": daily,
                "nodes": monitor.snapshot(), "recent_alerts": alerts, "unavailable": down,
                "operations": ops, "interbank": interbank.stats()})


# ----------------------------- Clientes -------------------------------------
@router.get("/clients")
def clients(admin: dict = Depends(require_admin)):
    central = fetch_all("SELECT id, full_name, email, region, status, created_at, last_login_at FROM users "
                        "WHERE role='CLIENT' ORDER BY full_name")
    regional_data, down = _each_region("/api/admin/clients", admin["token"])
    by_id = {c["id"]: c for rows in regional_data.values() for c in rows}
    result = []
    for c in out(central):
        r = by_id.get(c["id"], {})
        result.append({**c, "account_number": r.get("account_number"), "currency": r.get("currency"),
                       "balance": r.get("balance"), "account_status": r.get("account_status"),
                       "regional_available": c["region"] in regional_data})
    return {"clients": result, "unavailable": down}


class NewClientIn(BaseModel):
    full_name: str = Field(min_length=3, max_length=120)
    email: str = Field(max_length=160)
    password: str = Field(min_length=8, max_length=128)
    region: str = Field(pattern="^(EUROPE|AMERICA|AFRICA)$")
    initial_deposit: Decimal = Field(default=Decimal("0"), ge=0, le=Decimal("1000000"), decimal_places=2)


@router.post("/clients", status_code=201)
def new_client(body: NewClientIn, request: Request, admin: dict = Depends(require_admin)):
    return create_client(body.full_name, body.email, body.password, body.region, body.initial_deposit,
                         admin, client_ip(request))


class EditClientIn(BaseModel):
    full_name: str | None = Field(default=None, min_length=3, max_length=120)
    email: str | None = Field(default=None, max_length=160)


@router.patch("/clients/{user_id}")
def edit_client(user_id: str, body: EditClientIn, admin: dict = Depends(require_admin)):
    user = fetch_one("SELECT * FROM users WHERE id=%s AND role='CLIENT'", (user_id,))
    if not user:
        raise HTTPException(404, "Cliente inexistente")
    email = body.email.strip().lower() if body.email else None
    if email and not EMAIL_RE.match(email):
        raise HTTPException(422, "Email inválido")
    try:
        regional.call(user["region"], "PATCH", f"/internal/clients/{user_id}",
                      json={"full_name": body.full_name, "email": email})
    except regional.NodeUnavailable as exc:
        raise HTTPException(503, str(exc))
    with pool.connection() as conn:
        conn.execute("UPDATE users SET full_name=COALESCE(%s, full_name), email=COALESCE(%s, email) WHERE id=%s",
                     (body.full_name, email, user_id))
    audit.log("ADMIN", "CLIENT_EDITED", actor=admin, entity="user", entity_id=user_id,
              details=body.model_dump(exclude_none=True))
    return {"updated": True}


# ----------------------------- Contas ---------------------------------------
@router.get("/accounts")
def accounts(admin: dict = Depends(require_admin)):
    data, down = _each_region("/api/admin/accounts", admin["token"])
    rows = [a for region_rows in data.values() for a in region_rows]
    return {"accounts": rows, "unavailable": down}


@router.get("/accounts/{number}/movements")
def account_movements(number: str, admin: dict = Depends(require_admin)):
    region = regional.region_of_account(number)
    if not region:
        raise HTTPException(404, "Conta inexistente")
    try:
        return regional.call(region, "GET", f"/api/accounts/{number}/movements", token=admin["token"])
    except regional.NodeUnavailable as exc:
        raise HTTPException(503, str(exc))
    except regional.RegionalError as exc:
        raise HTTPException(exc.status, exc.detail)


class AccountStatusIn(BaseModel):
    status: str = Field(pattern="^(ACTIVE|BLOCKED)$")


@router.patch("/accounts/{number}")
def set_account_status(number: str, body: AccountStatusIn, admin: dict = Depends(require_admin)):
    region = regional.region_of_account(number)
    if not region:
        raise HTTPException(404, "Conta inexistente")
    try:
        res = regional.call(region, "PATCH", f"/internal/accounts/{number}", json={"status": body.status})
    except regional.NodeUnavailable as exc:
        raise HTTPException(503, str(exc))
    except regional.RegionalError as exc:
        raise HTTPException(exc.status, exc.detail)
    audit.log("ADMIN", f"ACCOUNT_{body.status}", actor=admin, entity="account", entity_id=number)
    return res


# ----------------------------- Transacções ----------------------------------
@router.get("/transactions")
def transactions(status: str | None = None, limit: int = 200, admin: dict = Depends(require_admin)):
    sql = """SELECT t.*, u.full_name AS initiated_by_name FROM transactions t
             JOIN users u ON u.id = t.initiated_by"""
    params: list = []
    if status == "PENDING_ALL":
        sql += f" WHERE t.status IN {PENDING}"
    elif status:
        sql += " WHERE t.status = %s"
        params.append(status.upper())
    sql += " ORDER BY t.created_at DESC LIMIT %s"
    params.append(min(limit, 1000))
    return out(fetch_all(sql, params))


@router.get("/transactions/{tx_id}/verify")
def verify_transaction(tx_id: str, admin: dict = Depends(require_admin)):
    """Verifica a integridade SHA-256: coordenador vs participantes (estado gravado em cada nó)."""
    tx = coordinator.get_transaction(tx_id)
    if not tx:
        raise HTTPException(404, "Transacção inexistente")
    report = {"transaction_id": tx_id, "coordinator_hash": tx["integrity_hash"], "participants": []}
    from gsb_security import integrity_hash
    for region in {tx["source_region"], tx["destination_region"]}:
        try:
            for p in regional.call(region, "GET", f"/internal/2pc/{tx_id}"):
                recomputed = integrity_hash(p["message"]) if p.get("message") else None
                report["participants"].append({
                    "node": config.REGIONS[region]["node"], "role": p["role"], "state": p["state"],
                    "stored_hash": p["integrity_hash"], "recomputed_hash": recomputed,
                    "matches_coordinator": p["integrity_hash"] == tx["integrity_hash"] == recomputed})
        except (regional.NodeUnavailable, regional.RegionalError) as exc:
            report["participants"].append({"node": config.REGIONS[region]["node"], "error": str(exc)})
    report["valid"] = bool(report["participants"]) and all(p.get("matches_coordinator") for p in report["participants"])
    return report


@router.get("/operations", tags=["Depósitos e levantamentos"])
def admin_operations(status: str | None = None, type: str | None = None, channel: str | None = None,
                     admin: dict = Depends(require_admin)):
    sql = "SELECT o.*, u.full_name AS client_name FROM operations o JOIN users u ON u.id = o.user_id WHERE TRUE"
    params: list = []
    if status == "PENDING_ALL":
        sql += " AND o.status IN ('PENDING','PROVIDER_CONFIRMED','BANK_DEBITED','COMPENSATION_PENDING')"
    elif status:
        sql += " AND o.status = %s"
        params.append(status.upper())
    for col, val in (("type", type), ("channel", channel)):
        if val:
            sql += f" AND o.{col} = %s"
            params.append(val.upper())
    rows = fetch_all(sql + " ORDER BY o.created_at DESC LIMIT 300", params)
    return [{**operations.public_view(r), "client_name": r["client_name"]} for r in rows]


@router.post("/recovery/run")
def run_recovery(admin: dict = Depends(require_admin)):
    stats = {**coordinator.recover_once(), **operations.recover_once(), **interbank.recover_once()}
    audit.log("ADMIN", "RECOVERY_TRIGGERED", actor=admin, details=stats)
    return stats


# ----------------------------- Nós, BD e alertas ----------------------------
@router.get("/nodes")
def nodes(admin: dict = Depends(require_admin)):
    snap = monitor.check_all()
    activity = fetch_all("""SELECT node, count(*) AS events, max(ts) AS last_event FROM audit_logs
                            WHERE ts > now() - interval '1 hour' GROUP BY node""")
    return out({"nodes": snap, "coordinator": {
        "node": config.NODE_NAME, "inflight_transactions": len(coordinator._inflight),
        "recovery_interval_s": config.RECOVERY_INTERVAL, "presumed_abort_after_s": config.PRESUMED_ABORT_AFTER},
        "activity_last_hour": activity, "network": {
            "subnet": "172.28.0.0/24", "dns": {
                "node1-central": "172.28.0.10", "node1-db": "172.28.0.11", "nfs-server": "172.28.0.12",
                "node2-europe": "172.28.0.20", "node2-db": "172.28.0.21",
                "node2-europe-b": "172.28.0.22", "node2-db-b": "172.28.0.23",
                "node3-america": "172.28.0.30", "node3-db": "172.28.0.31",
                "node3-america-b": "172.28.0.32", "node3-db-b": "172.28.0.33", "legacy-java": "172.28.0.40"}}})


@router.get("/databases")
def databases(admin: dict = Depends(require_admin)):
    central = fetch_one("""SELECT version() AS version, current_database() AS database,
                           pg_size_pretty(pg_database_size(current_database())) AS size,
                           (SELECT count(*) FROM pg_stat_activity WHERE datname=current_database()) AS connections,
                           inet_server_addr()::text AS server_ip""")
    central["tls"] = fetch_one("SELECT ssl, version AS tls_version, cipher FROM pg_stat_ssl WHERE pid=pg_backend_pid()")
    central["tables"] = fetch_all("SELECT relname AS table, n_live_tup AS rows FROM pg_stat_user_tables ORDER BY relname")
    central["node"] = "node1-central"
    data, down = _each_region("/api/admin/db-status", admin["token"])
    return out({"central": central, **{r.lower(): d for r, d in data.items()}, "unavailable": down})


@router.get("/alerts")
def alerts(limit: int = 100, admin: dict = Depends(require_admin)):
    return out(fetch_all("SELECT * FROM node_alerts ORDER BY ts DESC LIMIT %s", (min(limit, 500),)))


class ChaosIn(BaseModel):
    region: str = Field(pattern="^(EUROPE|AMERICA|AFRICA)$")
    refuse_prepare: bool = False
    fail_commit: bool = False
    fail_operations: bool = False
    refuse_operations: bool = False


@router.post("/chaos")
def chaos(body: ChaosIn, admin: dict = Depends(require_admin)):
    """Injecção de falhas para a demonstração (recusa no PREPARE / falha no COMMIT)."""
    try:
        # o modo de falha é aplicado às DUAS réplicas da região (comportam-se como um só nó lógico)
        res = regional.call_all(body.region, "POST", "/internal/chaos", token=admin["token"],
                                json=body.model_dump(exclude={"region"}))
        res = next(v for v in res.values() if "error" not in v)
    except regional.NodeUnavailable as exc:
        raise HTTPException(503, str(exc))
    audit.log("ADMIN", "CHAOS_SET", actor=admin, details=body.model_dump())
    return res


# ----------------------------- Auditoria e NFS ------------------------------
@router.get("/audit")
def audit_logs(category: str | None = None, limit: int = 200, admin: dict = Depends(require_admin)):
    sql, params = "SELECT * FROM audit_logs", []
    if category:
        sql += " WHERE category = %s"
        params.append(category.upper())
    sql += " ORDER BY id DESC LIMIT %s"
    params.append(min(limit, 1000))
    return out(fetch_all(sql, params))


@router.get("/audit/verify")
def audit_verify(admin: dict = Depends(require_admin)):
    return audit.verify_chain()


@router.get("/audit/regional/{region}")
def regional_audit(region: str, admin: dict = Depends(require_admin)):
    try:
        return regional.call(region.upper(), "GET", "/api/admin/audit", token=admin["token"])
    except (regional.NodeUnavailable, KeyError) as exc:
        raise HTTPException(503, str(exc))


@router.get("/nfs/files")
def nfs_files(prefix: str = "", admin: dict = Depends(require_admin)):
    try:
        return {"mount": gsb_nfs.mount_info(), "files": gsb_nfs.list_files(prefix)}
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except OSError as exc:
        raise HTTPException(503, str(exc))


@router.get("/nfs/file")
def nfs_file(path: str, admin: dict = Depends(require_admin)):
    try:
        data = gsb_nfs.read_file(path)
    except (OSError, ValueError) as exc:
        raise HTTPException(404, str(exc))
    text = data.decode("utf-8", errors="replace") if not path.endswith(".pdf") else "<ficheiro PDF>"
    return {"path": path, "size": len(data), "sha256": sha256_hex(data), "content": text[-20000:]}


@router.post("/reports/generate")
def generate_report(admin: dict = Depends(require_admin)):
    """Gera um relatório no NFS (escrito pelo Nó 1) e pede aos Nós 2 e 3 que o leiam."""
    now = dt.datetime.now(dt.timezone.utc)
    report = {
        "report": "Relatório diário de operações", "generated_at": now.isoformat(), "generated_by": config.NODE_NAME,
        "transactions": out(fetch_all("SELECT status, count(*) AS n, sum(amount) AS total FROM transactions "
                                      "GROUP BY status")),
        "alerts_24h": fetch_one("SELECT count(*) AS n FROM node_alerts WHERE ts > now() - interval '1 day'")["n"],
        "nodes": {k: v["status"] for k, v in monitor.snapshot().items()},
    }
    content = json.dumps(report, indent=2, ensure_ascii=False).encode()
    try:
        path = gsb_nfs.write_file("reports", f"relatorio-{now.strftime('%H%M%S')}.json", content)
    except OSError as exc:
        raise HTTPException(503, str(exc))
    cross = {"node1-central": gsb_nfs.describe_file(path)}
    for region, info in config.REGIONS.items():
        try:
            cross[info["node"]] = regional.call(region, "POST", "/internal/nfs/read", json={"path": path})
        except regional.NodeUnavailable as exc:
            cross[info["node"]] = {"exists": False, "error": str(exc)}
    same = len({c.get("sha256") for c in cross.values() if c.get("exists")}) == 1
    audit.log("ADMIN", "REPORT_GENERATED", actor=admin, details={"nfs_path": path, "consistent_across_nodes": same})
    return {"path": path, "sha256": sha256_hex(content), "read_from_nodes": cross, "consistent_across_nodes": same}


@router.post("/nfs/cross-check")
def nfs_cross_check(path: str, admin: dict = Depends(require_admin)):
    cross = {"node1-central": gsb_nfs.describe_file(path)}
    for region, info in config.REGIONS.items():
        try:
            cross[info["node"]] = regional.call(region, "POST", "/internal/nfs/read", json={"path": path})
        except regional.NodeUnavailable as exc:
            cross[info["node"]] = {"exists": False, "error": str(exc)}
    return cross


# ----------------------------- Alta disponibilidade -------------------------
@router.get("/ha")
def ha_overview(admin: dict = Depends(require_admin)):
    """Topologia de cada região: réplicas da aplicação, primária/réplica PostgreSQL, failovers."""
    return out({"regions": {r: ha.snapshot(r) for r in config.REGIONS}, "events": ha.events(40),
                "served_by": dict(regional.SERVED_BY),
                "settings": {"check_interval_s": config.HA_INTERVAL, "failover_after_s": config.FAILOVER_AFTER,
                             "request_wait_s": config.FAILOVER_WAIT}})


# ----------------------------- Nós físicos (Europa, África, América) --------
import httpx as _httpx  # noqa: E402

from . import etcd as _etcd  # noqa: E402

_lab = _httpx.Client(verify=config.CA_FILE, timeout=_httpx.Timeout(8.0, connect=2.0))


@router.get("/cluster")
def cluster(admin: dict = Depends(require_admin)):
    """Vista dos 3 nós: contentores ligados, regiões que cada nó serve (primária) ou guarda (réplica),
    membros do quórum etcd e histórico de failovers."""
    try:
        lab = _lab.get(config.LABCTL_URL + "/nodes", headers={"Authorization": f"Bearer {admin['token']}"}).json()
    except Exception as exc:  # noqa: BLE001
        lab = {"error": str(exc)}
    quorum = _etcd.members()
    regions = {r: ha.snapshot(r) for r in config.REGIONS}
    nodes = {}
    for key, n in config.NODES.items():
        cont = set(n["containers"])
        serving = [r for r, snap in regions.items() if snap["primary"] in cont]
        replicas = [r for r, snap in regions.items() if any(h in cont for h in snap["in_sync_standbys"])]
        info = lab.get(key, {}) if isinstance(lab, dict) else {}
        nodes[key] = {"key": key, "label": n["label"], "home": n["home"], "home_label": config.REGIONS[n["home"]]["label"],
                      "hosts_replica_of": n["hosts_replica_of"], "power": info.get("power", "UNKNOWN"),
                      "busy": info.get("busy"), "containers": info.get("containers", []),
                      "running": info.get("running"), "total": info.get("total"),
                      "serving": serving, "replica_of": replicas, "etcd": quorum["members"].get(n["etcd"], "DOWN")}
    resp = {r: {"region": r, "label": snap["label"], "currency": config.REGIONS[r]["currency"],
                "primary": snap["primary"], "primary_node": snap["primary_node"],
                "home_node": next(n["label"] for n in config.NODES.values() if n["home"] == r),
                "temporary": bool(snap["primary"]) and snap["primary"] != snap["home_db"],
                "in_sync": snap["in_sync_standbys"], "failover_pending": snap["failover_pending"],
                "epoch": (snap["leader"] or {}).get("epoch"), "last_failover": snap["last_failover"],
                "available": bool(snap["primary"]) and snap["quorum"]}
            for r, snap in regions.items()}
    return out({"nodes": nodes, "regions": resp, "quorum": quorum, "events": ha.events(25),
                "lab_error": lab.get("error") if isinstance(lab, dict) else None})


class PowerIn(BaseModel):
    on: bool


@router.post("/cluster/{node}/power")
def cluster_power(node: str, body: PowerIn, admin: dict = Depends(require_admin)):
    if node not in config.NODES:
        raise HTTPException(404, "Nó desconhecido")
    try:
        r = _lab.post(f"{config.LABCTL_URL}/nodes/{node}/power", json={"on": body.on},
                      headers={"Authorization": f"Bearer {admin['token']}"})
    except _httpx.HTTPError as exc:
        raise HTTPException(503, f"Controlador de laboratório indisponível: {exc.__class__.__name__}")
    if r.status_code >= 400:
        raise HTTPException(r.status_code, r.json().get("detail", "erro"))
    audit.log("ADMIN", "NODE_POWER_ON" if body.on else "NODE_POWER_OFF", actor=admin, entity="node", entity_id=node,
              details={"node": config.NODES[node]["label"]})
    return r.json()


# ----------------------------- Utilizadores ---------------------------------
@router.get("/users")
def users(admin: dict = Depends(require_admin)):
    return out(fetch_all("SELECT id, full_name, email, role, region, status, created_at, last_login_at "
                         "FROM users ORDER BY role, full_name"))


class NewAdminIn(BaseModel):
    full_name: str = Field(min_length=3, max_length=120)
    email: str = Field(max_length=160)
    password: str = Field(min_length=8, max_length=128)


@router.post("/users", status_code=201)
def new_admin(body: NewAdminIn, admin: dict = Depends(require_admin)):
    email = body.email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(422, "Email inválido")
    validate_password_strength(body.password)
    if fetch_one("SELECT 1 FROM users WHERE email=%s", (email,)):
        raise HTTPException(409, "Email já registado")
    row = fetch_one("INSERT INTO users (full_name, email, password_hash, role) VALUES (%s,%s,%s,'ADMIN') "
                    "RETURNING id", (body.full_name, email, hash_password(body.password)))
    audit.log("ADMIN", "ADMIN_CREATED", actor=admin, entity="user", entity_id=str(row["id"]))
    return out(row)


class UserStatusIn(BaseModel):
    status: str = Field(pattern="^(ACTIVE|BLOCKED)$")


@router.patch("/users/{user_id}")
def set_user_status(user_id: str, body: UserStatusIn, admin: dict = Depends(require_admin)):
    if user_id == admin["id"]:
        raise HTTPException(422, "Não pode bloquear a sua própria conta de administrador")
    row = fetch_one("UPDATE users SET status=%s WHERE id=%s RETURNING id, status", (body.status, user_id))
    if not row:
        raise HTTPException(404, "Utilizador inexistente")
    audit.log("ADMIN", f"USER_{body.status}", actor=admin, entity="user", entity_id=user_id)
    return out(row)


# ----------------------------- Banco parceiro (Java) ------------------------
@router.get("/partner/accounts", tags=["Interoperabilidade"])
def partner_accounts(admin: dict = Depends(require_admin)):
    try:
        return legacy.partner_accounts(token=admin["token"])
    except legacy.LegacyUnavailable as exc:
        raise HTTPException(503, str(exc))
    except legacy.LegacyError as exc:
        raise HTTPException(502, exc.message)
