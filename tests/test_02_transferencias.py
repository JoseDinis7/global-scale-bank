"""FASES 6/7 — Regras bancárias e transferência distribuída com 2PC (Europa <-> América)."""
import uuid
from decimal import Decimal

from gsb_test_lib import (ADMIN, ANA, BRUNO, CARLOS, NODE1, account, check, finish, http, log, login,
                          save_evidence, transfer)

log("== Teste 2: transferências distribuídas (2PC) e regras bancárias ==")
ana, bruno, carlos, admin = login(ANA), login(BRUNO), login(CARLOS), login(ADMIN)
a0, b0 = account(ana), account(bruno)
log(f"  Saldos iniciais: Ana {a0['account_number']} = {a0['balance']} {a0['currency']} | "
    f"Bruno {b0['account_number']} = {b0['balance']} {b0['currency']}")

# ------------------------------------------------------------ 2PC EUR -> USD
log("\n-- Transferência Europa -> América: 100.00 EUR (Ana -> Bruno) --")
key = f"demo-{uuid.uuid4()}"
status, tx = transfer(ana, a0["account_number"], b0["account_number"], "100.00", key, "Pagamento de serviços")
log(f"  HTTP {status} estado={tx.get('status')} taxa={tx.get('exchange_rate')} "
    f"convertido={tx.get('converted_amount')} {tx.get('destination_currency')}")
check("Transferência confirmada (COMMITTED)", status == 201 and tx["status"] == "COMMITTED")
check("Dois participantes em nós diferentes", {p["node"] for p in tx["participants"]} == {"node2-europe", "node3-america"})
check("Ambos os participantes COMMITTED", all(p["state"] == "COMMITTED" for p in tx["participants"]))
check("Câmbio registado (original, taxa demo, convertido)",
      tx["exchange_rate"] == "1.085" and tx["converted_amount"] == "108.50" and tx["rate_is_demo"] is True)
check("Hash SHA-256 registado", len(tx["integrity_hash"] or "") == 64, tx["integrity_hash"])
a1, b1 = account(ana), account(bruno)
check("Débito na Europa (BD do Nó 2)", Decimal(a1["balance"]) == Decimal(a0["balance"]) - Decimal("100.00"),
      f"{a0['balance']} -> {a1['balance']} EUR")
check("Crédito na América (BD do Nó 3)", Decimal(b1["balance"]) == Decimal(b0["balance"]) + Decimal("108.50"),
      f"{b0['balance']} -> {b1['balance']} USD")
save_evidence("02_transferencia_eu_us", {"before": {"ana": a0, "bruno": b0}, "transaction": tx,
                                         "after": {"ana": a1, "bruno": b1}})

# ------------------------------------------------------------ idempotência
log("\n-- Idempotência: repetir exactamente o mesmo pedido --")
status, again = transfer(ana, a0["account_number"], b0["account_number"], "100.00", key, "Pagamento de serviços")
check("Repetição devolve a mesma transacção sem novo débito",
      status == 200 and again["id"] == tx["id"] and again["idempotent_replay"] is True)
check("Saldo inalterado após repetição", account(ana)["balance"] == a1["balance"])
status, other = transfer(ana, a0["account_number"], b0["account_number"], "5.00", key)
check("Mesma chave com dados diferentes é rejeitada (409)", status == 409, str(other))

# ------------------------------------------------------------ sentido inverso USD -> EUR
log("\n-- Transferência América -> Europa: 50.00 USD (Bruno -> Ana) --")
status, tx2 = transfer(bruno, b0["account_number"], a0["account_number"], "50.00")
check("USD -> EUR confirmada", status == 201 and tx2["status"] == "COMMITTED",
      f"{tx2.get('amount')} USD -> {tx2.get('converted_amount')} EUR @ {tx2.get('exchange_rate')}")

# ------------------------------------------------------------ mesma região
c0 = account(carlos)
status, tx3 = transfer(ana, a0["account_number"], c0["account_number"], "10.00")
check("Transferência dentro da Europa (sem câmbio)", status == 201 and tx3["exchange_rate"] == "1"
      and tx3["converted_amount"] == "10.00")

# ------------------------------------------------------------ regras de negócio
log("\n-- Regras bancárias --")
bal = account(ana)["balance"]
for amount, label in (("0", "montante zero"), ("-10", "montante negativo"), ("10.555", "3 casas decimais"),
                      ("abc", "montante não numérico")):
    status, body = transfer(ana, a0["account_number"], b0["account_number"], amount)
    check(f"Rejeita {label}", status == 422, str(body.get("detail")))
status, body = transfer(ana, a0["account_number"], b0["account_number"], "999999.00")
check("Rejeita saldo insuficiente", status == 422 and "insuficiente" in body["detail"], body["detail"])
status, body = transfer(ana, a0["account_number"], "GSB-US-299999", "1.00")
check("Rejeita conta de destino inexistente (regista ABORTED)", status == 409 and body["status"] == "ABORTED",
      body.get("failure_reason"))
status, body = transfer(ana, a0["account_number"], "XYZ-00-000000", "1.00")
check("Rejeita prefixo de conta desconhecido", status == 404, body.get("detail"))
status, body = transfer(ana, a0["account_number"], a0["account_number"], "1.00")
check("Rejeita origem = destino", status == 422)
status, body = transfer(ana, b0["account_number"], a0["account_number"], "1.00")
check("Rejeita débito de conta de outro cliente (403)", status == 403, body.get("detail"))
check("Nenhuma regra falhada alterou o saldo", account(ana)["balance"] == bal)

log("\n-- Conta bloqueada --")
http("PATCH", f"{NODE1}/api/admin/accounts/{c0['account_number']}", {"status": "BLOCKED"}, token=admin)
status, body = transfer(carlos, c0["account_number"], a0["account_number"], "1.00")
check("Conta bloqueada não pode transferir", status == 422 and "bloqueada" in body["detail"])
status, body = transfer(ana, a0["account_number"], c0["account_number"], "1.00")
check("Conta bloqueada não pode receber (ABORTED)", body.get("status") == "ABORTED", body.get("failure_reason"))
http("PATCH", f"{NODE1}/api/admin/accounts/{c0['account_number']}", {"status": "ACTIVE"}, token=admin)
status, body = transfer(carlos, c0["account_number"], a0["account_number"], "1.00")
check("Após reactivação volta a transferir", status == 201)

# ------------------------------------------------------------ comprovativo e integridade
log("\n-- Comprovativo e verificação de integridade --")
status, pdf, hdrs = http("GET", f"{NODE1}/api/transfers/{tx['id']}/receipt", token=ana, raw=True)
check("Comprovativo PDF descarregado", status == 200 and pdf[:4] == b"%PDF", f"{len(pdf)} bytes")
check("Comprovativo arquivado no NFS", hdrs.get("x-gsb-nfs-path", "").startswith("receipts/"),
      hdrs.get("x-gsb-nfs-path"))
status, _, _ = http("GET", f"{NODE1}/api/transfers/{tx['id']}/receipt", token=carlos, raw=True)
check("Outro cliente não acede ao comprovativo (403)", status == 403)
status, ver = http("GET", f"{NODE1}/api/admin/transactions/{tx['id']}/verify", token=admin)
check("SHA-256 igual no coordenador e nos 2 participantes", status == 200 and ver["valid"],
      f"{len(ver['participants'])} participantes")
save_evidence("02_verificacao_integridade", ver)

raise SystemExit(finish("02_transferencias"))
