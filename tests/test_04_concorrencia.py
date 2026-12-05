"""FASE 12 — Concorrência: muitas transferências em paralelo nunca geram saldo negativo nem
perdas/criação de dinheiro; pedidos duplicados em paralelo executam apenas uma vez."""
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

from gsb_test_lib import (ADMIN, CARLOS, DIANA, NODE1, account, check, finish, http, log, login, save_evidence,
                          transfer)

log("== Teste 4: concorrência ==")
carlos, diana, admin = login(CARLOS), login(DIANA), login(ADMIN)
c0, d0 = account(carlos), account(diana)
log(f"  Carlos {c0['account_number']} = {c0['balance']} EUR | Diana {d0['account_number']} = {d0['balance']} USD")

# Montante escolhido para que só ~metade dos pedidos caiba no saldo
n = 30
amount = (Decimal(c0["available"]) / Decimal(n // 2)).quantize(Decimal("0.01"))
log(f"\n-- {n} transferências simultâneas de {amount} EUR (saldo só chega para ~{n // 2}) --")
with ThreadPoolExecutor(max_workers=n) as pool:
    results = list(pool.map(lambda _: transfer(carlos, c0["account_number"], d0["account_number"], amount), range(n)))

committed = [b for s, b in results if s == 201]
rejected = [b for s, b in results if s != 201]
c1, d1 = account(carlos), account(diana)
debited = Decimal(c0["balance"]) - Decimal(c1["balance"])
credited = Decimal(d1["balance"]) - Decimal(d0["balance"])
expected_debit = sum(Decimal(t["amount"]) for t in committed)
expected_credit = sum(Decimal(t["converted_amount"]) for t in committed)
log(f"  confirmadas={len(committed)} rejeitadas={len(rejected)}  débito={debited} EUR  crédito={credited} USD")
check("Algumas confirmadas e as restantes rejeitadas", 0 < len(committed) < n)
check("Saldo final nunca negativo", Decimal(c1["balance"]) >= 0, c1["balance"])
check("Nenhum valor ficou reservado (sem transacções 'penduradas')", Decimal(c1["reserved"]) == 0)
check("Débito total = soma das transferências confirmadas", debited == expected_debit, f"{debited} == {expected_debit}")
check("Crédito total = soma dos valores convertidos confirmados", credited == expected_credit,
      f"{credited} == {expected_credit}")
check("Rejeições por falta de saldo têm motivo claro",
      all("insuficiente" in str(b.get("detail") or b.get("failure_reason")) for b in rejected),
      str({str(b.get("detail") or b.get("failure_reason")) for b in rejected}))

log("\n-- 10 pedidos IGUAIS (mesma idempotency_key) em paralelo --")
key = f"dup-{uuid.uuid4()}"
before = account(diana)["balance"]
with ThreadPoolExecutor(max_workers=10) as pool:
    dup = list(pool.map(lambda _: transfer(diana, d0["account_number"], c0["account_number"], "1.00", key), range(10)))
ids = {b.get("id") for s, b in dup if isinstance(b, dict)}
after = account(diana)["balance"]
check("Uma única transacção criada", len(ids) == 1, f"ids={ids}")
check("Débito aplicado uma só vez", Decimal(before) - Decimal(after) == Decimal("1.00"), f"{before} -> {after}")
status, txs = http("GET", f"{NODE1}/api/admin/transactions?limit=1000", token=admin)
check("Registo do coordenador sem duplicados da chave", sum(1 for t in txs if t["idempotency_key"] == key) == 1)

save_evidence("04_concorrencia", {"parallel_requests": n, "amount_each": str(amount), "committed": len(committed),
                                  "rejected": len(rejected), "debited_eur": str(debited),
                                  "credited_usd": str(credited), "final_carlos": c1, "final_diana": d1})
raise SystemExit(finish("04_concorrencia"))
