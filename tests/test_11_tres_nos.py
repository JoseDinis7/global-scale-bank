"""Três nós (Europa, África, América) com replicação em anel e quórum etcd.

Para cada nó: desligá-lo (botão do painel -> controlador de laboratório), fazer uma transferência PARA uma
conta da região desse nó (outro nó assume), confirmar débito/crédito, voltar a ligá-lo e esperar pelo
failback (o nó volta a ser primário da sua região, sem perda nem duplicação de dados).
Por fim: dois nós desligados -> sem quórum -> escritas recusadas (nenhum dado inconsistente).
"""
import atexit
import time
import uuid
from decimal import Decimal

from gsb_test_lib import ADMIN, ANA, BRUNO, NODE1, account, check, docker, finish, http, log, login, save_evidence, wait_until

log("== Teste 11: três nós — failover entre regiões, failback e quórum ==")
admin, ana, bruno = login(ADMIN), login(ANA), login(BRUNO)
amelia = login(("amelia.cossa@gsb.local", "Cliente@2026"))
ACC = {"EUROPE": ("GSB-EU-100001", ana), "AMERICA": ("GSB-US-200001", bruno), "AFRICA": ("GSB-AF-300001", amelia)}
NODE_OF = {"EUROPE": "europa", "AFRICA": "africa", "AMERICA": "america"}
HOME_DB = {"EUROPE": "node2-db", "AMERICA": "node3-db", "AFRICA": "node4-db"}
REPLICA_DB = {"EUROPE": "node2-db-b", "AMERICA": "node3-db-b", "AFRICA": "node4-db-b"}
DBUSER = {"EUROPE": "gsb_europe", "AMERICA": "gsb_america", "AFRICA": "gsb_africa"}
evidence = {}


def cluster():
    return http("GET", f"{NODE1}/api/admin/cluster", token=admin)[1]


def power(node, on):
    return http("POST", f"{NODE1}/api/admin/cluster/{node}/power", {"on": on}, token=admin)


atexit.register(lambda: [power(n, True) for n in ("europa", "africa", "america")])


def normal():
    d = cluster()
    return d["quorum"]["quorum"] and all(x["available"] and not x["temporary"] and x["in_sync"] for x in d["regions"].values())


def balances(region, db):
    return docker("exec", f"gsb-{db}", "psql", "-U", DBUSER[region], "-d", DBUSER[region], "-tAc",
                  "SELECT string_agg(account_number || '=' || balance, ',' ORDER BY account_number) FROM accounts").strip()


def transfer(src_region, dst_region, amount):
    src, tok = ACC[src_region]
    t0 = time.time()
    s, t = http("POST", f"{NODE1}/api/transfers", {"source_account": src, "destination_account": ACC[dst_region][0],
                                                    "amount": str(amount), "idempotency_key": str(uuid.uuid4())},
                token=tok, timeout=90)
    return s, t, time.time() - t0


wait_until(normal, timeout=180, interval=3, desc="distribuição normal")
d = cluster()
log("\n-- A. Os três nós activos --")
check("Quórum etcd 3/3", d["quorum"]["healthy"] == 3)
for r, x in d["regions"].items():
    check(f"{r}: primária no nó de origem ({x['primary_node']}) e réplica síncrona noutro nó", not x["temporary"] and bool(x["in_sync"]))
for a, b in (("EUROPE", "AFRICA"), ("AFRICA", "AMERICA"), ("AMERICA", "EUROPE")):
    s, t, _ = transfer(a, b, "10.00" if a != "AFRICA" else "500.00")
    check(f"Transferência {a} -> {b}", t.get("status") == "COMMITTED", t.get("converted_amount"))

for region, src in (("AMERICA", "EUROPE"), ("EUROPE", "AMERICA"), ("AFRICA", "EUROPE")):
    node = NODE_OF[region]
    log(f"\n-- {region}: desligar o nó {node} (botão do painel) --")
    dst_tok = ACC[region][1]
    before = Decimal(account(dst_tok)["balance"]) if region != "EUROPE" else None
    power(node, False)
    wait_until(lambda: cluster()["nodes"][node]["power"] == "OFF", timeout=60, desc="nó desligado")
    s, t, secs = transfer(src, region, "20.00")
    log(f"  transferência {src} -> {region}: HTTP {s} {t.get('status')} em {secs:.1f} s")
    check(f"Transferência PARA {region} concluída com o nó {node} desligado", t.get("status") == "COMMITTED", f"{secs:.1f} s")
    x = cluster()["regions"][region]
    check(f"{region} servida temporariamente por outro nó ({x['primary_node']}) — réplica promovida com quórum",
          x["temporary"] and x["primary"] == REPLICA_DB[region], f"época {x['epoch']}")
    if before is not None:
        check("Crédito aplicado na conta de destino", Decimal(account(dst_tok)["balance"]) == before + Decimal(t["converted_amount"]))
    evidence[f"{region}_down"] = {"transfer": t, "seconds": round(secs, 1), "region": x}
    log(f"-- {region}: voltar a ligar o nó {node} --")
    power(node, True)
    wait_until(normal, timeout=240, interval=3, desc=f"failback de {region}")
    x = cluster()["regions"][region]
    check(f"Failback: {region} voltou a ser servida pelo seu nó ({x['primary_node']}), época {x['epoch']}",
          x["primary"] == HOME_DB[region])
    check(f"{region}: dados iguais na primária e na réplica (sem perda nem duplicação)",
          balances(region, HOME_DB[region]) == balances(region, REPLICA_DB[region]))

log("\n-- Sem quórum: dois nós desligados (América e África) --")
power("america", False)
power("africa", False)
wait_until(lambda: not cluster()["quorum"]["quorum"], timeout=60, desc="perda de quórum")
time.sleep(5)   # janela de confiança da última confirmação de liderança (3,5 s)
a0 = account(ana)["balance"]
s, op = http("POST", f"{NODE1}/api/client/operations", {"account_number": "GSB-EU-100001", "type": "DEPOSIT",
                                                         "channel": "CASH", "amount": "1.00",
                                                         "idempotency_key": str(uuid.uuid4())}, token=ana, timeout=60)
check("Sem quórum (1 de 3), até a Europa recusa escritas — nenhum nó isolado escreve", s in (409, 503) and account(ana)["balance"] == a0,
      f"HTTP {s} {str(op.get('detail') or op.get('failure_reason'))[:90]}")
power("america", True)
power("africa", True)
wait_until(normal, timeout=300, interval=3, desc="cluster recuperado")
check("Quórum restabelecido e as três regiões de volta à distribuição normal", True)
s, t, _ = transfer("EUROPE", "AMERICA", "1.00")
check("Transferências de novo normais", t.get("status") == "COMMITTED")

save_evidence("11_tres_nos", evidence)
raise SystemExit(finish("11_tres_nos"))
