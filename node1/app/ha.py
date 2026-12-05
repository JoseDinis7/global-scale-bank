"""Gestor de alta disponibilidade (failover automático) das regiões — corre no Nó 1.

Topologia de cada região (ex.: América):
    zona A: node3-america (aplicação) + node3-db   (PostgreSQL)
    zona B: node3-america-b (aplicação) + node3-db-b (PostgreSQL)
  * as duas aplicações estão ACTIVAS e ligam-se sempre à instância PRIMÁRIA da BD;
  * a outra instância é uma RÉPLICA síncrona (cada commit confirmado já está nas duas).

A cada HA_INTERVAL segundos o gestor pergunta às aplicações da região o papel de cada instância
(/internal/ha/status) e decide:
  * 1 primária                -> normal; regista se a réplica está "em sincronia" (elegível p/ failover)
  * 0 primárias, réplica viva -> a primária falhou: ao fim de FAILOVER_AFTER segundos PROMOVE a réplica,
                                 se ela estava em sincronia (garantia de zero perda de dados)
  * 2 primárias (split-brain) -> mantém a primária registada e ISOLA (fence) a outra
Cada mudança gera um evento (tabela ha_events), um alerta, auditoria e registo no NFS.
"""
from __future__ import annotations

import datetime as dt
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

import gsb_nfs

from . import audit, config, etcd
from .auth import issuer
from .db import fetch_all, pool

_client = httpx.Client(verify=config.CA_FILE, timeout=httpx.Timeout(4.0, connect=2.0))
STATE: dict[str, dict] = {r: {"primary": None, "standbys": [], "eligible": set(), "missing_since": None,
                              "failover_pending": False, "apps": {}, "dbs": {}, "last_failover": None,
                              "checked_at": None, "split_brain": False, "quorum": True, "leader": None,
                              "eligible_since": {}}
                          for r in config.REGIONS}
_lock = threading.Lock()
_changed = threading.Condition(_lock)
_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="ha-check")


def _headers() -> dict:
    return {"Authorization": f"Bearer {issuer.service_token()}", "X-GSB-Caller": config.NODE_NAME}


def _app_call(url: str, method: str, path: str, json=None, timeout=None):
    r = _client.request(method, url + path, headers=_headers(), json=json, timeout=timeout)
    r.raise_for_status()
    return r.json()


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _event(region: str, event: str, severity: str, status: str, message: str, **details) -> None:
    """status: estado que o alerta representa para o componente (UP / DOWN / DEGRADED)."""
    try:
        with pool.connection() as conn:
            conn.execute("""INSERT INTO ha_events (region, event, severity, message, details)
                            VALUES (%s,%s,%s,%s,%s::jsonb)""",
                         (region, event, severity, message, json.dumps(details, default=str)))
            conn.execute("INSERT INTO node_alerts (node, severity, status, message) VALUES (%s,%s,%s,%s)",
                         ((details.get("node") or config.REGIONS[region]["node"])[:20], severity, status, message))
    except Exception as exc:  # noqa: BLE001
        print(f"[ha] evento não gravado: {exc}")
    audit.log("SYSTEM", f"HA_{event}", entity="region", entity_id=region, details={"message": message, **details})
    gsb_nfs.append_event("system", {"action": f"HA_{event}", "region": region, "message": message})
    print(f"[ha] {region} {event}: {message}")


def check_region(region: str) -> dict:
    info = config.REGIONS[region]
    views, apps = [], {}
    futures = [(rep, _pool.submit(_app_call, rep["url"], "GET", "/internal/ha/status")) for rep in info["replicas"]]
    for rep, fut in futures:      # as duas aplicações são consultadas em paralelo
        try:
            views.append((rep, fut.result(timeout=6)))
            apps[rep["node"]] = "UP"
        except Exception as exc:  # noqa: BLE001
            apps[rep["node"]] = f"DOWN ({exc.__class__.__name__})"
    # junta as vistas das aplicações: uma instância está viva se alguma aplicação a vê viva
    dbs: dict[str, dict] = {h: {"host": h, "up": False, "role": "DOWN"} for h in info["dbs"]}
    for rep, v in views:
        for d in v["dbs"]:
            if d.get("up") and not dbs[d["host"]].get("up"):
                dbs[d["host"]] = {**d, "seen_by": rep["node"]}
    primaries = [h for h, d in dbs.items() if d["role"] == "PRIMARY"]
    standbys = [h for h, d in dbs.items() if d["role"] == "STANDBY"]
    st = STATE[region]
    first = st["checked_at"] is None
    prev_primary, prev_eligible = st["primary"], set(st["eligible"])

    # liderança registada no quórum etcd (leitura linearizável: só responde com maioria 2 de 3)
    try:
        leader, rev = etcd.get(etcd.leader_key(region))
        quorum = True
    except etcd.EtcdUnavailable:
        leader, rev, quorum = None, None, False
    epoch = (leader or {}).get("epoch", 0)
    if st["quorum"] != quorum and not first:
        _event(region, "QUORUM_OK" if quorum else "NO_QUORUM", "INFO" if quorum else "CRITICAL",
               "UP" if quorum else "DOWN",
               f"{region}: quórum etcd {'restabelecido' if quorum else 'PERDIDO — nenhuma liderança pode mudar e as escritas são recusadas'}")
    with _lock:
        st.update(quorum=quorum, leader=leader)

    home = info["dbs"][0]           # instância da região no seu próprio nó (distribuição normal)
    if len(primaries) == 1:
        primary = primaries[0]
        in_sync = {r["application_name"] for r in dbs[primary].get("replicas", [])
                   if r.get("state") == "streaming" and r.get("sync_state") in ("sync", "quorum")}
        eligible = {h for h in standbys if h in in_sync}
        now = time.time()
        with _lock:
            st.update(primary=primary, missing_since=None, failover_pending=False, split_brain=False, eligible=eligible)
            for h in eligible:
                st["eligible_since"].setdefault(h, now)
            for h in list(st["eligible_since"]):
                if h not in eligible:
                    del st["eligible_since"][h]
        if quorum and (leader is None or leader.get("primary") != primary):
            etcd.set_leader(region, primary, "registo inicial" if leader is None else "primária observada",
                            rev or 0, epoch + 1)
        if not first:
            if prev_primary and prev_primary != primary and (st["last_failover"] or {}).get("to") != primary:
                _event(region, "PRIMARY_CHANGED", "WARNING", "UP", f"{region}: a primária passou a ser {primary}",
                       node=primary)
            for h in eligible - prev_eligible:
                _event(region, "REPLICA_SYNCED", "INFO", "UP",
                       f"{region}: {h} é réplica síncrona de {primary} — redundância reposta", node=h)
            for h in prev_eligible - eligible - {primary}:
                _event(region, "REDUNDANCY_LOST", "WARNING", "DEGRADED",
                       f"{region}: a réplica {h} deixou de acompanhar a primária {primary} — a região continua a "
                       f"funcionar, mas sem redundância (replicação passa a assíncrona)", node=h)
        # FAILBACK: o nó de origem voltou e está sincronizado -> repor a distribuição normal
        if (quorum and primary != home and home in eligible and views
                and now - st["eligible_since"].get(home, now) >= config.FAILBACK_AFTER):
            _failback(region, primary, home, views, rev, epoch)
    elif len(primaries) > 1:
        keep = (leader or {}).get("primary") if (leader or {}).get("primary") in primaries else (
            prev_primary if prev_primary in primaries else max(primaries, key=lambda h: dbs[h].get("timeline") or 0))
        for other in [h for h in primaries if h != keep]:
            try:
                _app_call(views[0][0]["url"], "POST", "/internal/ha/fence", json={"host": other})
                dbs[other] = {**dbs[other], "role": "FENCED"}
                _event(region, "SPLIT_BRAIN_FENCED", "CRITICAL", "DEGRADED",
                       f"{region}: duas primárias detectadas; {other} isolada (só leitura), {keep} mantém-se primária "
                       f"(líder registado no quórum etcd)", kept=keep, fenced=other, node=other)
            except Exception as exc:  # noqa: BLE001
                print(f"[ha] fence {other}: {exc}")
        with _lock:
            st.update(primary=keep, split_brain=True)
    else:
        candidates = [h for h in standbys if h in st["eligible"]]
        now = time.time()
        with _lock:
            if st["missing_since"] is None:
                st["missing_since"] = now
            st["failover_pending"] = bool(candidates and views and quorum)
            st["primary"] = None
            _changed.notify_all()
        if prev_primary is not None:
            _event(region, "PRIMARY_LOST", "CRITICAL", "DOWN",
                   f"{region}: a BD primária {prev_primary} deixou de responder"
                   + (f"; failover automático para {candidates[0]} em ~{config.FAILOVER_AFTER:.0f}s" if candidates and quorum
                      else "; sem quórum etcd — failover impossível" if not quorum
                      else "; nenhuma réplica em sincronia disponível — região indisponível"),
                   lost=prev_primary, node=prev_primary)
        # caso especial: a única primária está ISOLADA e todas as réplicas vivas copiam DELA (logo é ela que tem
        # os dados mais recentes) — com quórum, levanta-se o isolamento em vez de promover uma réplica atrasada
        fenced = [h for h, d in dbs.items() if d["role"] == "FENCED"]
        if not candidates and fenced and views and quorum:
            f = fenced[0]
            f_ip = dbs[f].get("ip", "").split("/")[0]
            followers_ok = all((dbs[h].get("receiver") or {}).get("sender_host") in (f, f_ip) for h in standbys)
            if (leader or {}).get("primary") == f or (standbys and followers_ok):
                try:
                    etcd.set_leader(region, f, "isolamento levantado: instância mais recente", rev or 0, epoch + 1)
                    _app_call(views[0][0]["url"], "POST", "/internal/ha/unfence", json={"host": f})
                    with _lock:
                        st.update(primary=f, missing_since=None, failover_pending=False)
                        _changed.notify_all()
                    _event(region, "UNFENCED", "WARNING", "UP",
                           f"{region}: {f} era a única primária (isolada) e as réplicas copiam dela — isolamento levantado "
                           f"com quórum, época {epoch + 1}", node=f, epoch=epoch + 1)
                except Exception as exc:  # noqa: BLE001
                    print(f"[ha] unfence {f}: {exc}")
        if candidates and views and quorum and now - st["missing_since"] >= config.FAILOVER_AFTER:
            target, rep = candidates[0], views[0][0]
            t0 = time.perf_counter()
            try:
                # 1) a nova liderança é gravada no quórum (compare-and-swap) ANTES da promoção
                if not etcd.set_leader(region, target, f"failover: {prev_primary or st.get('lost')} indisponível",
                                       rev or 0, epoch + 1):
                    raise RuntimeError("liderança alterada por outro gestor (CAS falhou)")
                res = _app_call(rep["url"], "POST", "/internal/ha/promote", json={"host": target}, timeout=40)
                ms = round((time.perf_counter() - t0) * 1000)
                downtime = round(time.time() - st["missing_since"], 1)
                with _lock:
                    st.update(primary=target, missing_since=None, failover_pending=False, eligible=set(),
                              last_failover={"at": _now(), "from": prev_primary or st.get("lost") or "?",
                                             "to": target, "via": rep["node"], "promote_ms": ms,
                                             "downtime_s": downtime, "epoch": epoch + 1, "kind": "FAILOVER"})
                    _changed.notify_all()
                _event(region, "FAILOVER", "WARNING", "UP",
                       f"{region}: failover automático — {target} ({_host_node(target)}) promovida a PRIMÁRIA com "
                       f"quórum etcd, época {epoch + 1} (sem primária durante {downtime}s)",
                       to=target, via=rep["node"], promote_ms=ms, downtime_s=downtime, node=target, epoch=epoch + 1,
                       result=res)
            except Exception as exc:  # noqa: BLE001
                print(f"[ha] promoção de {target} falhou: {exc}")
        elif prev_primary is not None:
            with _lock:
                st["lost"] = prev_primary
    with _lock:
        st.update(apps=apps, dbs=dbs, standbys=standbys, checked_at=_now())
        _changed.notify_all()
    return snapshot(region)


def _host_node(db_or_app: str) -> str:
    for key, n in config.NODES.items():
        if db_or_app in n["containers"]:
            return n["label"]
    return "?"


def _failback(region: str, current: str, home: str, views, rev, epoch: int) -> None:
    """Troca controlada: a instância do nó de origem volta a ser primária (sem perda de dados).

    1. liderança -> home no quórum (CAS)  2. a primária temporária é isolada (só leitura)
    3. espera-se que home tenha aplicado todo o WAL  4. home é promovida
    5. a antiga primária reinicia-se sozinha e volta como réplica (clone)."""
    st = STATE[region]
    with _lock:
        st.update(primary=None, failover_pending=True)
    t0 = time.perf_counter()
    try:
        if not etcd.set_leader(region, home, f"failback: {home} sincronizada", rev or 0, epoch + 1):
            raise RuntimeError("CAS falhou")
        res = _app_call(views[0][0]["url"], "POST", "/internal/ha/switchover", json={"old": current, "new": home},
                        timeout=40)
        ms = round((time.perf_counter() - t0) * 1000)
        with _lock:
            st.update(primary=home, failover_pending=False, eligible=set(), eligible_since={},
                      last_failover={"at": _now(), "from": current, "to": home, "via": views[0][0]["node"],
                                     "promote_ms": ms, "downtime_s": round(ms / 1000, 1), "epoch": epoch + 1,
                                     "kind": "FAILBACK"})
            _changed.notify_all()
        _event(region, "FAILBACK", "INFO", "UP",
               f"{region}: distribuição normal reposta — {home} ({_host_node(home)}) voltou a ser PRIMÁRIA, época "
               f"{epoch + 1}; {current} passa a réplica (troca em {ms} ms, sem perda de dados)",
               to=home, previous=current, node=home, epoch=epoch + 1, result=res)
    except Exception as exc:  # noqa: BLE001
        with _lock:
            st["failover_pending"] = False
            _changed.notify_all()
        print(f"[ha] failback {region}: {exc}")


def snapshot(region: str) -> dict:
    with _lock:
        st = STATE[region]
        return {"region": region, "label": config.REGIONS[region]["label"], "primary": st["primary"],
                "standbys": list(st["standbys"]), "in_sync_standbys": sorted(st["eligible"]),
                "redundant": bool(st["eligible"]) and all(v == "UP" for v in st["apps"].values()),
                "failover_pending": st["failover_pending"], "split_brain": st["split_brain"],
                "apps": dict(st["apps"]), "dbs": dict(st["dbs"]), "last_failover": st["last_failover"],
                "checked_at": st["checked_at"], "quorum": st["quorum"], "leader": st["leader"],
                "home_db": config.REGIONS[region]["dbs"][0],
                "primary_node": _host_node(st["primary"]) if st["primary"] else None,
                "replicas": [{"node": r["node"], "url": r["url"], "zone": r["zone"]}
                             for r in config.REGIONS[region]["replicas"]]}


def failover_pending(region: str) -> bool:
    return STATE[region]["failover_pending"]


def wait_for_primary(region: str, timeout: float) -> bool:
    """Bloqueia (até `timeout`) enquanto um failover desta região está em curso."""
    deadline = time.time() + timeout
    with _lock:
        while STATE[region]["primary"] is None and STATE[region]["failover_pending"]:
            left = deadline - time.time()
            if left <= 0:
                return False
            _changed.wait(left)
        return STATE[region]["primary"] is not None


def await_next_check(region: str, timeout: float) -> None:
    """Espera que o gestor HA conclua a próxima verificação desta região."""
    deadline = time.time() + timeout
    with _lock:
        seen = STATE[region]["checked_at"]
        while STATE[region]["checked_at"] == seen and time.time() < deadline:
            _changed.wait(max(0.1, deadline - time.time()))


def events(limit: int = 50) -> list[dict]:
    return fetch_all("SELECT * FROM ha_events ORDER BY ts DESC LIMIT %s", (limit,))


def ha_loop(stop: threading.Event) -> None:
    def one(region):
        try:
            check_region(region)
        except Exception as exc:  # noqa: BLE001
            print(f"[ha] {region}: {exc}")

    while True:
        list(_pool.map(one, config.REGIONS))     # as regiões são verificadas em paralelo
        if stop.wait(config.HA_INTERVAL):
            return
