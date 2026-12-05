"""Alta disponibilidade da região: primária + réplica PostgreSQL com replicação síncrona.

Esta aplicação (zona A ou B) observa as DUAS instâncias da sua região e executa, a pedido do Nó 1
(gestor de failover), as acções de HA:
  status()  -> papel de cada instância (PRIMARY / STANDBY / FENCED / DOWN), atraso, modo síncrono
  promote() -> promove a réplica a primária (pg_promote) quando a primária falhou
  fence()   -> isola uma primária "a mais" (só leitura), se alguma vez houver duas (split-brain)

Também gere o modo de replicação: com a réplica a acompanhar, os commits só terminam depois de
confirmados pela réplica (synchronous_standby_names='*' -> nenhum dado se perde num failover). Se a
réplica cair, passa a assíncrono para a primária não ficar bloqueada, e volta a síncrono quando ela
regressa. A eligibilidade de uma réplica para failover depende disso (ver node1/app/ha.py).
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait

import psycopg
from psycopg.rows import dict_row

from . import config

_cache: dict = {"ts": 0.0, "data": None}
_cache_lock = threading.Lock()
_probe = ThreadPoolExecutor(max_workers=4, thread_name_prefix="ha-probe")
PROBE_DEADLINE = 2.5
EVENTS: list[dict] = []          # últimas acções de HA executadas por esta aplicação
_last_primary: dict = {"host": None}


def _connect(host: str) -> psycopg.Connection:
    return psycopg.connect(config.direct_dsn(host), autocommit=True, row_factory=dict_row)


def _db_status(host: str) -> dict:
    try:
        with _connect(host) as conn:
            row = conn.execute("""SELECT pg_is_in_recovery() AS in_recovery,
                                         current_setting('default_transaction_read_only') AS read_only,
                                         current_setting('synchronous_standby_names') AS sync_names,
                                         (SELECT timeline_id FROM pg_control_checkpoint()) AS timeline,
                                         inet_server_addr()::text AS ip""").fetchone()
            info = {"host": host, "up": True, "ip": row["ip"], "timeline": row["timeline"],
                    "in_recovery": row["in_recovery"]}
            if row["in_recovery"]:
                rep = conn.execute("""SELECT status, sender_host, pg_last_wal_receive_lsn()::text AS receive_lsn,
                                             pg_last_wal_replay_lsn()::text AS replay_lsn,
                                             EXTRACT(EPOCH FROM now() - pg_last_xact_replay_timestamp())::float AS lag_s
                                      FROM pg_stat_wal_receiver""").fetchone()
                info.update(role="STANDBY", receiver=rep)
            else:
                info["role"] = "FENCED" if row["read_only"] == "on" else "PRIMARY"
                info["sync_mode"] = "SYNC" if row["sync_names"] else "ASYNC"
                info["lsn"] = conn.execute("SELECT pg_current_wal_lsn()::text AS l").fetchone()["l"]
                info["replicas"] = conn.execute(
                    """SELECT application_name, client_addr::text AS client_addr, state, sync_state,
                              pg_wal_lsn_diff(pg_current_wal_lsn(), replay_lsn)::bigint AS lag_bytes
                       FROM pg_stat_replication""").fetchall()
            return info
    except Exception as exc:  # noqa: BLE001
        return {"host": host, "up": False, "role": "DOWN", "error": f"{exc.__class__.__name__}: {str(exc)[:120]}"}


def status(max_age: float = 1.5) -> dict:
    with _cache_lock:
        if _cache["data"] and time.time() - _cache["ts"] < max_age:
            return _cache["data"]
    # as instâncias são verificadas em paralelo e com prazo: uma instância parada (IP que deixou de
    # responder) não pode atrasar a resposta sobre a outra
    futures = {h: _probe.submit(_db_status, h) for h in config.DB_HOSTS}
    wait(futures.values(), timeout=PROBE_DEADLINE)
    dbs = [f.result() if f.done() else {"host": h, "up": False, "role": "DOWN", "error": "sem resposta (timeout)"}
           for h, f in futures.items()]
    primaries = [d["host"] for d in dbs if d["role"] == "PRIMARY"]
    data = {"app": config.NODE_NAME, "region": config.REGION, "dbs": dbs,
            "primary": primaries[0] if len(primaries) == 1 else None,
            "split_brain": len(primaries) > 1, "events": EVENTS[-10:],
            "leader": {"host": LEADER.get("host"), "epoch": LEADER.get("epoch"), "writes_allowed": leader_ok()[0]}}
    with _cache_lock:
        _cache.update(ts=time.time(), data=data)
    return data


def _event(action: str, **details) -> dict:
    ev = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "app": config.NODE_NAME, "action": action, **details}
    EVENTS.append(ev)
    del EVENTS[:-50]
    print(f"[ha] {ev}")
    return ev


def promote(host: str) -> dict:
    """Promove a réplica `host` a primária (só se estiver mesmo em recuperação)."""
    if host not in config.DB_HOSTS:
        raise ValueError("instância desconhecida nesta região")
    with _connect(host) as conn:
        if not conn.execute("SELECT pg_is_in_recovery() AS r").fetchone()["r"]:
            return _event("PROMOTE_SKIPPED", host=host, reason="já é primária")
        t0 = time.perf_counter()
        ok = conn.execute("SELECT pg_promote(true, 30) AS ok").fetchone()["ok"]
        # a nova primária ainda não tem réplica: assíncrona até a outra instância voltar
        conn.execute("ALTER SYSTEM SET synchronous_standby_names = ''")
        conn.execute("SELECT pg_reload_conf()")
    _cache["ts"] = 0
    _last_primary["host"] = host
    _refresh_pool()
    return _event("PROMOTED", host=host, ok=ok, duration_ms=round((time.perf_counter() - t0) * 1000))


def fence(host: str) -> dict:
    """Isola uma primária a mais: passa a só-leitura e desliga os clientes (deixa de ser escolhida)."""
    if host not in config.DB_HOSTS:
        raise ValueError("instância desconhecida nesta região")
    with _connect(host) as conn:
        conn.execute("ALTER SYSTEM SET default_transaction_read_only = on")
        conn.execute("SELECT pg_reload_conf()")
        conn.execute("""SELECT pg_terminate_backend(pid) FROM pg_stat_activity
                        WHERE backend_type = 'client backend' AND pid <> pg_backend_pid()""")
    _cache["ts"] = 0
    _refresh_pool()
    return _event("FENCED", host=host)


def unfence(host: str) -> dict:
    """Levanta o isolamento de uma primária que se provou ser a mais recente (decisão do Nó 1 com quórum)."""
    if host not in config.DB_HOSTS:
        raise ValueError("instância desconhecida nesta região")
    with _connect(host) as conn:
        conn.execute("ALTER SYSTEM SET default_transaction_read_only = off")
        conn.execute("SELECT pg_reload_conf()")
    _cache["ts"] = 0
    _last_primary["host"] = host
    _refresh_pool()
    return _event("UNFENCED", host=host)


def switchover(old: str, new: str) -> dict:
    """Troca controlada (failback): isola a primária actual, espera que a réplica aplique todo o WAL
    e promove-a. A antiga primária, isolada, reinicia-se e volta como réplica (ha_entrypoint.sh)."""
    if old not in config.DB_HOSTS or new not in config.DB_HOSTS:
        raise ValueError("instância desconhecida nesta região")
    t0 = time.perf_counter()
    fence(old)
    with _connect(old) as conn:
        lsn = conn.execute("SELECT pg_current_wal_lsn()::text AS l").fetchone()["l"]
    with _connect(new) as conn:
        for _ in range(60):
            if conn.execute("SELECT pg_wal_lsn_diff(pg_last_wal_replay_lsn(), %s::pg_lsn) >= 0 AS ok",
                            (lsn,)).fetchone()["ok"]:
                break
            time.sleep(0.25)
        else:
            raise RuntimeError("a réplica não alcançou a primária a tempo")
    ev = promote(new)
    return _event("SWITCHOVER", old=old, new=new, lsn=lsn, duration_ms=round((time.perf_counter() - t0) * 1000),
                  promote=ev)


# --------------------------------------------------------------------------- liderança (quórum etcd)
LEADER: dict = {"host": None, "epoch": None, "ts": 0.0, "error": None}


def _etcd_leader() -> dict | None:
    import base64
    import json
    import ssl
    import urllib.request
    ctx = ssl.create_default_context(cafile=config.CA_FILE)
    ctx.load_cert_chain(f"{config.CERT_DIR}/server.crt", f"{config.CERT_DIR}/server.key")   # TLS mútuo com o etcd
    body = json.dumps({"key": base64.b64encode(f"/gsb/regions/{config.REGION}/leader".encode()).decode()}).encode()
    last = None
    for ep in config.ETCD_ENDPOINTS:
        try:
            req = urllib.request.Request(ep + "/v3/kv/range", data=body, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, context=ctx, timeout=1.0) as r:
                kvs = json.loads(r.read()).get("kvs") or []
                return json.loads(base64.b64decode(kvs[0]["value"])) if kvs else {}
        except Exception as exc:  # noqa: BLE001
            last = exc
    raise RuntimeError(f"etcd sem quórum: {last.__class__.__name__ if last else '?'}")


def leader_loop(stop: threading.Event) -> None:
    """Lê (com quórum) quem é o líder da região. Sem confirmação recente, a app recusa escritas."""
    while not stop.wait(1.0):
        try:
            v = _etcd_leader()
            LEADER.update(host=v.get("primary"), epoch=v.get("epoch"), ts=time.time(), error=None)
        except Exception as exc:  # noqa: BLE001
            LEADER["error"] = str(exc)[:120]


def leader_ok() -> tuple[bool, str]:
    if not config.ETCD_ENDPOINTS:
        return True, ""
    # janela de confiança (3,5 s) < tempo até um failover (4 s + detecção): nunca há dois escritores
    if time.time() - LEADER["ts"] > 3.5:
        return False, f"sem confirmação de liderança no quórum etcd ({LEADER['error'] or 'a aguardar'})"
    if LEADER["host"] != _last_primary["host"]:
        return False, f"a BD em uso ({_last_primary['host']}) não é a líder registada no quórum ({LEADER['host']})"
    return True, ""


def _refresh_pool() -> None:
    from .db import pool
    try:
        pool.reset()     # novo pool ligado já à nova primária
    except Exception as exc:  # noqa: BLE001
        print(f"[ha] pool.reset: {exc}")


def sync_loop(stop: threading.Event) -> None:
    """Mantém a replicação síncrona sempre que a réplica acompanha; assíncrona se ela cair."""
    from . import db
    while not stop.wait(config.HA_SYNC_INTERVAL):
        try:
            found = None
            for host in config.DB_HOSTS:
                try:
                    with _connect(host) as conn:
                        row = conn.execute("""SELECT pg_is_in_recovery() AS r,
                                                     current_setting('default_transaction_read_only') AS ro,
                                                     current_setting('synchronous_standby_names') AS sync""").fetchone()
                        if row["r"] or row["ro"] == "on":
                            continue
                        found = host
                        streaming = conn.execute("SELECT count(*) AS n FROM pg_stat_replication "
                                                 "WHERE state = 'streaming'").fetchone()["n"] > 0
                        want = "*" if streaming else ""
                        if row["sync"] != want:
                            conn.execute(f"ALTER SYSTEM SET synchronous_standby_names = '{want}'")
                            conn.execute("SELECT pg_reload_conf()")
                            _event("SYNC_MODE", host=host, mode="SYNC" if want else "ASYNC",
                                   reason="réplica a acompanhar" if want else "réplica indisponível")
                        if _last_primary["host"] != host:
                            if _last_primary["host"] is not None:   # failover pedido a outra réplica da app
                                _event("PRIMARY_SWITCHED", host=host, previous=_last_primary["host"])
                                _refresh_pool()
                            _last_primary["host"] = host
                except psycopg.OperationalError:
                    continue
            db.PRIMARY_AVAILABLE["ok"] = found is not None
        except Exception as exc:  # noqa: BLE001
            print(f"[ha] sync_loop: {exc}")
