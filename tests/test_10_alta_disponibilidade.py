"""Alta disponibilidade — redundância das regiões (2 réplicas, replicação síncrona, failover automático).

Cada região tem duas réplicas: zona A (node3-america + node3-db) e zona B (node3-america-b + node3-db-b).
As duas aplicações estão activas; a BD da zona que não é primária é uma réplica SÍNCRONA.

1. Topologia: primária + réplica síncrona em cada região; dados iguais nas duas instâncias.
2. Falha da ZONA PRIMÁRIA (aplicação + BD): failover automático e a transferência é feita na mesma.
3. A zona volta: a antiga primária regressa como réplica (sem split-brain); redundância reposta.
4. Failover no sentido inverso (failback).
5. Réplica em baixo: a primária passa a assíncrona e continua a aceitar escritas.
6. Split-brain provocado (réplica promovida à força): o Nó 1 isola-a e ela ressincroniza-se sozinha.
7. Europa: a aplicação da zona A cai e os pedidos passam para a zona B.
"""
import atexit
import time
import uuid
from decimal import Decimal

from gsb_test_lib import (ADMIN, ANA, BRUNO, NODE1, account, check, compose, docker, finish, http, log, login,
                          save_evidence, wait_until)

log("== Teste 10: alta disponibilidade (redundância e failover automático) ==")
admin, ana, bruno = login(ADMIN), login(ANA), login(BRUNO)
ana_acc, bruno_acc = account(ana)["account_number"], account(bruno)["account_number"]
ZONE = {"node3-db": ("node3-america", "node3-db"), "node3-db-b": ("node3-america-b", "node3-db-b")}
evidence = {}
atexit.register(lambda: compose("start", "node3-america", "node3-db", "node3-america-b", "node3-db-b", "node2-europe"))


def ha(region="AMERICA"):
    return http("GET", f"{NODE1}/api/admin/ha", token=admin)[1]["regions"][region]


def ha_events():
    return http("GET", f"{NODE1}/api/admin/ha", token=admin)[1]["events"]


def redundant(region="AMERICA"):
    r = ha(region)
    return r["primary"] and r["redundant"] and r["in_sync_standbys"]


def tx(amount, src_tok=ana, src=ana_acc, dst=bruno_acc):
    t0 = time.perf_counter()
    s, t = http("POST", f"{NODE1}/api/transfers", {"source_account": src, "destination_account": dst,
                                                    "amount": str(amount), "idempotency_key": str(uuid.uuid4())},
                token=src_tok, timeout=90)
    return s, t, time.perf_counter() - t0


def sql(db, query):
    return docker("exec", f"gsb-{db}", "psql", "-U", "gsb_america", "-d", "gsb_america", "-tAc", query).strip()


def balances(db):
    return sql(db, "SELECT string_agg(account_number || '=' || balance, ',' ORDER BY account_number) FROM accounts")


def synced(primary, standby):
    """Réplica síncrona, a funcionar e com os mesmos dados (espera pelo fim da ressincronização)."""
    r = ha()
    return (r["primary"] == primary and standby in r["in_sync_standbys"] and r["dbs"][primary].get("sync_mode") == "SYNC"
            and balances(primary) == balances(standby))


# ---------------------------------------------------------------- 1
log("\n-- 1. Topologia e replicação --")
wait_until(lambda: redundant("AMERICA") and redundant("EUROPE"), timeout=90, desc="as duas regiões redundantes")
for region in ("EUROPE", "AMERICA"):
    r = ha(region)
    p = r["dbs"][r["primary"]]
    log(f"  {region}: primária={r['primary']} réplica síncrona={r['in_sync_standbys']} apps={r['apps']}")
    check(f"{region}: uma primária, uma réplica SÍNCRONA e as duas aplicações activas",
          len(r["in_sync_standbys"]) == 1 and p["sync_mode"] == "SYNC" and all(v == "UP" for v in r["apps"].values()))
evidence["topology"] = {r: ha(r) for r in ("EUROPE", "AMERICA")}
s, t, _ = tx("5.00")
r = ha()
primary, standby = r["primary"], r["in_sync_standbys"][0]
check("Transferência replicada: saldos IGUAIS na primária e na réplica (leitura directa das duas BD)",
      t["status"] == "COMMITTED" and balances(primary) == balances(standby), balances(standby)[:90])
check("A réplica recusa escritas (hot standby, só leitura)",
      "read-only" in docker("exec", f"gsb-{standby}", "psql", "-U", "gsb_america", "-d", "gsb_america", "-c",
                            "UPDATE accounts SET balance = balance", check=False))


def zone_failover(step):
    r = ha()
    primary, standby = r["primary"], r["in_sync_standbys"][0]
    app, db = ZONE[primary]
    log(f"\n-- {step}. Falha da zona da PRIMÁRIA: docker compose stop {app} {db} --")
    b0 = Decimal(account(bruno)["balance"])
    compose("stop", app, db)
    s, t, secs = tx("12.00")
    log(f"  HTTP {s} {t.get('status')} em {secs:.1f} s — {t.get('failure_reason') or 'ok'}")
    check(f"Transferência para a América FEITA com a zona {app}/{db} em baixo", t.get("status") == "COMMITTED",
          f"{secs:.1f} s")
    r = ha()
    check(f"Failover automático: {standby} promovida a PRIMÁRIA", r["primary"] == standby,
          f"sem primária durante {(r['last_failover'] or {}).get('downtime_s')} s")
    check("Nenhum dado perdido (saldo do Bruno = anterior + crédito novo)",
          Decimal(account(bruno)["balance"]) == b0 + Decimal(t["converted_amount"]))
    ev = next((e for e in ha_events() if e["event"] == "FAILOVER"), None)
    check("Failover registado (ha_events, alertas, auditoria)", ev is not None, ev and ev["message"][:110])
    evidence[f"failover_{step}"] = {"transfer": t, "seconds": round(secs, 1), "ha": r, "event": ev}

    log(f"\n-- {step}b. A zona volta: docker compose start {app} {db} --")
    compose("start", db, app)
    wait_until(lambda: synced(standby, db), timeout=150, interval=3, desc="redundância reposta")
    check(f"{db} regressou como RÉPLICA síncrona de {standby} (sem split-brain)", True)
    check("Dados iguais nas duas instâncias após a ressincronização", balances(standby) == balances(db))


zone_failover("2")
zone_failover("3")   # sentido inverso (failback)

# ---------------------------------------------------------------- 5
r = ha()
primary, standby = r["primary"], r["in_sync_standbys"][0]
log(f"\n-- 5. Réplica em baixo: docker compose stop {standby} --")
compose("stop", standby)
s, t, secs = tx("3.00")
check("A primária continua a aceitar escritas (passa a assíncrona)", t.get("status") == "COMMITTED", f"{secs:.1f} s")
wait_until(lambda: any(e["event"] == "REDUNDANCY_LOST" for e in ha_events()), timeout=30, desc="REDUNDANCY_LOST")
check("Perda de redundância registada (WARNING)", True)
compose("start", standby)
wait_until(lambda: synced(primary, standby), timeout=150, interval=3, desc="réplica de volta")
check("Réplica de volta e síncrona; replicação de novo SÍNCRONA, dados iguais", True)

# ---------------------------------------------------------------- 6
r = ha()
primary, standby = r["primary"], r["in_sync_standbys"][0]
log(f"\n-- 6. Split-brain provocado: promover {standby} à força (pg_promote) com a primária viva --")
docker("exec", f"gsb-{standby}", "psql", "-U", "gsb_america", "-d", "gsb_america", "-tAc", "SELECT pg_promote()")
wait_until(lambda: any(e["event"] == "SPLIT_BRAIN_FENCED" for e in ha_events())
           and ha()["dbs"][standby]["role"] != "PRIMARY", timeout=30, desc="split-brain isolado")
r = ha()
check(f"Nó 1 detecta duas primárias e mantém {primary}; {standby} isolada (só leitura)",
      r["primary"] == primary and r["dbs"][standby]["role"] in ("FENCED", "DOWN", "STANDBY"), r["dbs"][standby]["role"])
s, t, _ = tx("2.00")
check("As escritas continuam na primária correcta", t.get("status") == "COMMITTED")
def healed():
    r = ha()
    return (r["primary"] == primary and r["dbs"][standby]["role"] == "STANDBY" and standby in r["in_sync_standbys"]
            and balances(primary) == balances(standby))


wait_until(healed, timeout=150, interval=5, desc="auto-reparação")
check(f"{standby} reiniciou-se sozinha, foi clonada de novo e voltou como réplica síncrona (auto-reparação)", True)

# ---------------------------------------------------------------- 7
log("\n-- 7. Europa: aplicação da zona A em baixo (docker compose stop node2-europe) --")
compose("stop", "node2-europe")
s, d = http("POST", f"{NODE1}/api/client/operations", {"account_number": ana_acc, "type": "DEPOSIT", "channel": "CASH",
                                                        "amount": "1.00", "idempotency_key": str(uuid.uuid4())}, token=ana)
check("Depósito na Europa servido pela réplica node2-europe-b", s == 201 and d["status"] == "COMPLETED")
served = http("GET", f"{NODE1}/api/admin/ha", token=admin)[1]["served_by"]
check("O Nó 1 encaminhou para a réplica B", served.get("EUROPE") == "node2-europe-b", served.get("EUROPE"))
compose("start", "node2-europe")

save_evidence("10_alta_disponibilidade", evidence)
raise SystemExit(finish("10_alta_disponibilidade"))
