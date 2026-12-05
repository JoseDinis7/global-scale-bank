"""FASE 12 — Tolerância a falhas (cenário obrigatório do enunciado + falhas durante o 2PC).

A) Nó 3 desligado: com uma réplica em baixo a transferência continua a ser feita (redundância);
   com a região inteira em baixo é abortada sem débito; o sistema detecta a falha, regista-a e
   recupera quando o nó volta. (Failover da base de dados: ver test_10_alta_disponibilidade.py.)
B) Falha na FASE 2 (COMMIT) do Nó 3: o débito não é aplicado até o crédito ser
   confirmado; o coordenador conclui a transacção automaticamente.
C) Nó 3 vota NÃO no PREPARE: ROLLBACK global e libertação da reserva na Europa.
D) Queda do COORDENADOR (Nó 1) com uma transacção por concluir: recuperação no arranque.
"""
import time
from decimal import Decimal

from gsb_test_lib import (ADMIN, ANA, BRUNO, NODE1, NODE3, account, check, compose, docker, finish, http, log,
                          login, save_evidence, transfer, wait_until)

log("== Teste 5: tolerância a falhas ==")
admin, ana, bruno = login(ADMIN), login(ANA), login(BRUNO)
ana_acc, bruno_acc = account(ana)["account_number"], account(bruno)["account_number"]
evidence = {}


def node_status(name):
    return http("GET", f"{NODE1}/api/admin/nodes", token=admin)[1]["nodes"][name]["status"]


def chaos(**flags):
    return http("POST", f"{NODE1}/api/admin/chaos", {"region": "AMERICA", **flags}, token=admin)


# ---------------------------------------------------------------- A
log("\n-- A1. Iniciar e confirmar comunicação entre os 3 nós --")
for n in ("node2-europe", "node3-america"):
    check(f"{n} UP", node_status(n) == "UP")

log("\n-- A2. Transferência Europa -> América com todos os nós activos --")
a0, b0 = account(ana), account(bruno)
status, tx = transfer(ana, ana_acc, bruno_acc, "20.00")
check("Transferência confirmada", tx["status"] == "COMMITTED")
a1, b1 = account(ana), account(bruno)
check("Saldos actualizados nos dois nós", Decimal(a0["balance"]) - Decimal(a1["balance"]) == Decimal("20.00")
      and Decimal(b1["balance"]) - Decimal(b0["balance"]) == Decimal(tx["converted_amount"]))

import atexit
atexit.register(lambda: compose("start", "node3-america", "node3-america-b"))   # a América volta sempre

log("\n-- A3. Desligar o Nó 3 — réplica A (docker compose stop node3-america) --")
compose("stop", "node3-america")
wait_until(lambda: node_status("node3-america") == "DOWN", timeout=40, desc="monitor detectar node3-america DOWN")
check("Coordenador detecta node3-america como DOWN", True)
t0 = time.perf_counter()
status, tx_red = transfer(ana, ana_acc, bruno_acc, "30.00")
elapsed = int((time.perf_counter() - t0) * 1000)
log(f"  HTTP {status} estado={tx_red.get('status')} em {elapsed} ms (servida pela réplica B)")
check("REDUNDÂNCIA: a transferência para a América continua a ser feita (réplica node3-america-b)",
      tx_red.get("status") == "COMMITTED")
status, alerts = http("GET", f"{NODE1}/api/admin/alerts?limit=10", token=admin)
warn = next((a for a in alerts if a["node"] == "node3-america" and a["status"] == "DOWN"), None)
check("Alerta WARNING (a outra réplica continua a servir) — não CRITICAL",
      warn is not None and warn["severity"] == "WARNING", warn["message"] if warn else "")
a1, b1 = account(ana), account(bruno)
evidence["A3_redundancy_tx"] = tx_red

log("\n-- A4. Região América INTEIRA em baixo (as duas réplicas da aplicação) --")
compose("stop", "node3-america-b")
wait_until(lambda: node_status("node3-america-b") == "DOWN", timeout=40, desc="monitor detectar node3-america-b DOWN")
t0 = time.perf_counter()
status, tx_down = transfer(ana, ana_acc, bruno_acc, "30.00")
elapsed = int((time.perf_counter() - t0) * 1000)
log(f"  HTTP {status} estado={tx_down.get('status')} em {elapsed} ms — {tx_down.get('failure_reason')}")
check("Transferência rejeitada (ABORTED)", tx_down.get("status") == "ABORTED")
check("Motivo indica indisponibilidade do Nó 3", "indisponível" in (tx_down.get("failure_reason") or ""))
a2 = account(ana)
check("NÃO houve débito sem crédito (saldo da origem inalterado)", a2["balance"] == a1["balance"], a2["balance"])
check("Nenhum valor ficou reservado na origem", Decimal(a2["reserved"]) == 0)

log("\n-- A5. Disponibilidade parcial: a Europa continua a funcionar --")
status, accs = http("GET", f"{NODE1}/api/client/accounts", token=bruno)
check("Cliente da América recebe 503 claro (região em baixo)", status == 503, accs.get("detail", "")[:80])
status, tx_eu = transfer(ana, ana_acc, "GSB-EU-100002", "1.00")
check("Transferências dentro da Europa continuam a ser processadas", tx_eu.get("status") == "COMMITTED")

log("\n-- A6. Falha registada (alertas, auditoria e NFS) --")
status, alerts = http("GET", f"{NODE1}/api/admin/alerts?limit=15", token=admin)
down_alert = next((a for a in alerts if a["node"] == "node3-america-b" and a["status"] == "DOWN"), None)
check("Alerta CRITICAL quando a região fica sem réplicas", down_alert is not None and down_alert["severity"] == "CRITICAL",
      down_alert["message"] if down_alert else "")
status, audit = http("GET", f"{NODE1}/api/admin/audit?category=SYSTEM&limit=30", token=admin)
check("Evento NODE_DOWN na auditoria", any(e["action"] == "NODE_DOWN" for e in audit))
def nfs_has_node_down():
    out = docker("exec", "gsb-node2-europe", "sh", "-c",
                 "cat /mnt/gsb-shared/audit/*/*/*/node1-central-system.log 2>/dev/null", check=False)
    return "NODE_DOWN" in out
try:
    wait_until(nfs_has_node_down, timeout=60, desc="evento no NFS")
    nfs_ok = True
except AssertionError:
    nfs_ok = False
check("Evento NODE_DOWN visível no NFS (lido a partir do Nó 2)", nfs_ok)
evidence["A_alert"] = down_alert
evidence["A_aborted_tx"] = tx_down

log("\n-- A7. Reiniciar o Nó 3 (as duas réplicas) e verificar recuperação/consistência --")
compose("start", "node3-america", "node3-america-b")
wait_until(lambda: node_status("node3-america") == "UP" and node_status("node3-america-b") == "UP", timeout=120,
           desc="Nó 3 UP")
check("Nó 3 volta a UP (duas réplicas)", True)
b2 = account(bruno)
check("Saldo do Nó 3 consistente após reinício (dados persistidos)", b2["balance"] == b1["balance"], b2["balance"])
status, tx_after = transfer(ana, ana_acc, bruno_acc, "30.00")
check("Nova transferência após recuperação confirmada", tx_after.get("status") == "COMMITTED")
status, alerts = http("GET", f"{NODE1}/api/admin/alerts?limit=10", token=admin)
check("Alerta de recuperação (UP) registado", any(a["node"].startswith("node3-america") and a["status"] == "UP" for a in alerts))

# ---------------------------------------------------------------- B
log("\n-- B. Falha do Nó 3 durante a FASE 2 (COMMIT) --")
chaos(fail_commit=True)
a0, b0 = account(ana), account(bruno)
status, txb = transfer(ana, ana_acc, bruno_acc, "40.00")
log(f"  HTTP {status} estado={txb.get('status')} — {txb.get('failure_reason')}")
check("Transacção fica COMMITTING (decisão gravada, commit pendente)", status == 202 and txb["status"] == "COMMITTING")
a_mid = account(ana)
check("Origem NÃO debitada enquanto o crédito não for confirmado", a_mid["balance"] == a0["balance"])
check("Montante fica apenas RESERVADO na origem", Decimal(a_mid["reserved"]) == Decimal("40.00"), a_mid["reserved"])
chaos(fail_commit=False)
wait_until(lambda: http("GET", f"{NODE1}/api/transfers/{txb['id']}", token=ana)[1]["status"] == "COMMITTED",
           timeout=60, desc="recovery concluir COMMIT")
a_end, b_end = account(ana), account(bruno)
check("Recuperação automática concluiu o COMMIT", True)
check("Débito e crédito aplicados exactamente uma vez",
      Decimal(a0["balance"]) - Decimal(a_end["balance"]) == Decimal("40.00")
      and Decimal(b_end["balance"]) - Decimal(b0["balance"]) == Decimal(txb["converted_amount"]))
check("Reserva libertada", Decimal(a_end["reserved"]) == 0)
evidence["B_commit_recovered"] = http("GET", f"{NODE1}/api/transfers/{txb['id']}", token=ana)[1]

# ---------------------------------------------------------------- C
log("\n-- C. Nó 3 vota NÃO no PREPARE -> ROLLBACK --")
chaos(refuse_prepare=True)
a0 = account(ana)
status, txc = transfer(ana, ana_acc, bruno_acc, "50.00")
chaos(refuse_prepare=False)
check("Transacção ABORTED", txc["status"] == "ABORTED", txc.get("failure_reason"))
roles = {p["role"]: p["state"] for p in txc["participants"]}
check("Participante DEBIT (Europa) também foi abortado", roles.get("DEBIT") == "ABORTED", str(roles))
a1 = account(ana)
check("Reserva da Europa libertada, saldo intacto", a1["balance"] == a0["balance"] and Decimal(a1["reserved"]) == 0)
evidence["C_rollback"] = txc

# ---------------------------------------------------------------- D
log("\n-- D. Queda do COORDENADOR com transacção por concluir --")
chaos(fail_commit=True)
a0, b0 = account(ana), account(bruno)
status, txd = transfer(ana, ana_acc, bruno_acc, "15.00")
check("Transacção pendente antes da queda", txd["status"] == "COMMITTING")
compose("restart", "node1-central")
chaos_ok = False
def clear_chaos():
    global admin
    admin = login(ADMIN)
    return chaos(fail_commit=False)[0] == 200
wait_until(clear_chaos, timeout=120, desc="Nó 1 voltar")
wait_until(lambda: http("GET", f"{NODE1}/api/transfers/{txd['id']}", token=login(ANA))[1]["status"] == "COMMITTED",
           timeout=60, desc="recovery após reinício do coordenador")
check("Coordenador reiniciado concluiu a transacção a partir do log durável", True)
ana = login(ANA)
a1, b1 = account(ana), account(bruno)
check("Saldos finais consistentes", Decimal(a0["balance"]) - Decimal(a1["balance"]) == Decimal("15.00")
      and Decimal(b1["balance"]) - Decimal(b0["balance"]) == Decimal(txd["converted_amount"]))

status, pend = http("GET", f"{NODE1}/api/admin/transactions?status=PENDING_ALL", token=admin)
check("Nenhuma transacção pendente no fim", status == 200 and len(pend) == 0, f"{len(pend)} pendentes")
save_evidence("05_tolerancia_falhas", evidence)
raise SystemExit(finish("05_tolerancia_falhas"))
