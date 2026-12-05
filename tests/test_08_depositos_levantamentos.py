"""Depósitos e levantamentos (numerário, M-Pesa, e-Mola) — padrão Saga com compensação.

M-Pesa e e-Mola são SIMULADOS (carteiras com 50 000 MZN iniciais; números terminados em 000 = não
registado, 999 = operador indisponível).
"""
import hashlib
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

from gsb_test_lib import (ADMIN, ANA, BRUNO, NODE1, NODE2, account, check, docker, finish, http, log, login,
                          save_evidence, service_token, wait_until)

log("== Teste 8: depósitos e levantamentos ==")
ana, bruno, admin = login(ANA), login(BRUNO), login(ADMIN)
ana_acc, bruno_acc = account(ana)["account_number"], account(bruno)["account_number"]
suffix = uuid.uuid4().int % 10**6
MPESA = f"84{suffix:06d}1"          # número M-Pesa novo em cada execução (carteira com 50 000 MZN)
EMOLA = f"86{suffix:06d}2"
evidence = {}


def op(token, acc, typ, channel, amount, phone=None, key=None):
    return http("POST", f"{NODE1}/api/client/operations", {
        "account_number": acc, "type": typ, "channel": channel, "amount": str(amount), "phone": phone,
        "idempotency_key": key or str(uuid.uuid4())}, token=token)


def wallet(token, channel, phone):
    return Decimal(http("GET", f"{NODE1}/api/client/wallet?channel={channel}&phone={phone}", token=token)[1]["balance"])


def bal(token):
    return Decimal(account(token)["balance"])


def chaos(**flags):
    return http("POST", f"{NODE1}/api/admin/chaos", {"region": "EUROPE", **flags}, token=admin)


# ---------------------------------------------------------------- numerário
log("\n-- Numerário (balcão/ATM) --")
b0 = bal(ana)
s, d = op(ana, ana_acc, "DEPOSIT", "CASH", "200.00")
check("Depósito em numerário concluído", s == 201 and d["status"] == "COMPLETED", d.get("balance_after"))
check("Saldo creditado", bal(ana) == b0 + Decimal("200.00"))
s, w = op(ana, ana_acc, "WITHDRAWAL", "CASH", "50.00")
check("Levantamento em numerário gera código para o balcão/ATM", s == 201 and str(w.get("withdrawal_code")).startswith("LEV-"),
      w.get("withdrawal_code"))
check("Saldo debitado", bal(ana) == b0 + Decimal("150.00"))
evidence["cash"] = {"deposit": d, "withdrawal": w}

# ---------------------------------------------------------------- M-Pesa
log("\n-- Depósito a partir do M-Pesa (simulado) --")
b0, w0 = bal(ana), wallet(ana, "MPESA", MPESA)
s, d = op(ana, ana_acc, "DEPOSIT", "MPESA", "100.00", MPESA)
log(f"  HTTP {s} {d.get('status')} — {d.get('amount')} EUR = {d.get('external_amount')} MZN @ {d.get('exchange_rate')} "
    f"ref={d.get('provider_reference')}")
check("Depósito M-Pesa concluído", s == 201 and d["status"] == "COMPLETED")
check("Conversão EUR→MZN registada (taxa demo 69.5)", d["external_amount"] == "6950.00" and d["exchange_rate"] == "69.5")
check("Carteira M-Pesa debitada em MZN", wallet(ana, "MPESA", MPESA) == w0 - Decimal("6950.00"))
check("Conta creditada em EUR", bal(ana) == b0 + Decimal("100.00"))
check("Referência do operador registada", str(d.get("provider_reference", "")).startswith("MP"))
evidence["mpesa_deposit"] = d

log("\n-- Levantamento para o e-Mola (simulado) --")
b0, w0 = bal(ana), wallet(ana, "EMOLA", EMOLA)
s, w = op(ana, ana_acc, "WITHDRAWAL", "EMOLA", "30.00", EMOLA)
check("Levantamento e-Mola concluído", s == 201 and w["status"] == "COMPLETED", w.get("provider_reference"))
check("Carteira e-Mola creditada (30 EUR = 2085 MZN)", wallet(ana, "EMOLA", EMOLA) == w0 + Decimal("2085.00"))
check("Conta debitada", bal(ana) == b0 - Decimal("30.00"))
evidence["emola_withdrawal"] = w

log("\n-- Conta em USD (América): M-Pesa usa a taxa USD→MZN --")
s, d = op(bruno, bruno_acc, "DEPOSIT", "MPESA", "10.00", MPESA)
check("Depósito M-Pesa numa conta do Nó 3", s == 201 and d["external_amount"] == "639.00" and d["currency"] == "USD",
      f"{d.get('amount')} USD = {d.get('external_amount')} MZN")

# ---------------------------------------------------------------- validações
log("\n-- Validações --")
s, e = op(ana, ana_acc, "DEPOSIT", "MPESA", "5.00", EMOLA)
check("Número e-Mola rejeitado no canal M-Pesa (422)", s == 422, e.get("detail"))
s, e = op(ana, ana_acc, "DEPOSIT", "EMOLA", "5.00", "8612")
check("Número com algarismos insuficientes rejeitado", s == 422)
s, e = op(ana, ana_acc, "DEPOSIT", "MPESA", "5.00", None)
check("M-Pesa sem número rejeitado", s == 422)
s, e = op(ana, ana_acc, "WITHDRAWAL", "CASH", "999999.00")
check("Montante acima do limite rejeitado", s == 422, e.get("detail"))
s, e = op(ana, ana_acc, "WITHDRAWAL", "CASH", str(bal(ana) + 1))
check("Levantamento acima do saldo rejeitado", s == 422 and "insuficiente" in e["detail"])
s, e = op(ana, ana_acc, "DEPOSIT", "CASH", "0")
check("Montante zero rejeitado", s == 422)
s, e = op(ana, ana_acc, "DEPOSIT", "MPESA", "2200.00", MPESA)
check("Acima do limite por operação da carteira (152 900 MZN > 150 000) rejeitado", s == 422, e.get("detail"))
s, e = op(ana, ana_acc, "DEPOSIT", "MPESA", "1000.00", MPESA)
check("Saldo insuficiente na carteira (69 500 MZN) -> rejeitado sem alterar a conta",
      e.get("status") == "FAILED" and "insuficiente" in e.get("failure_reason", ""), e.get("failure_reason"))
s, e = op(ana, bruno_acc, "DEPOSIT", "CASH", "1.00")
check("Cliente não opera na conta de outro cliente (403)", s == 403)

log("\n-- Idempotência --")
key = str(uuid.uuid4())
b0 = bal(ana)
s1, r1 = op(ana, ana_acc, "DEPOSIT", "CASH", "7.00", key=key)
s2, r2 = op(ana, ana_acc, "DEPOSIT", "CASH", "7.00", key=key)
check("Repetição devolve a mesma operação", s2 == 200 and r1["id"] == r2["id"] and r2["idempotent_replay"])
check("Depósito aplicado uma só vez", bal(ana) == b0 + Decimal("7.00"))

# ---------------------------------------------------------------- Saga: falhas e compensações
log("\n-- Saga: operador não regista o número no levantamento -> estorno --")
b0 = bal(ana)
s, w = op(ana, ana_acc, "WITHDRAWAL", "MPESA", "20.00", "841234000")
check("Levantamento revertido (COMPENSATED)", w.get("status") == "COMPENSATED", w.get("failure_reason"))
check("Valor devolvido à conta (saldo igual ao inicial)", bal(ana) == b0)
mov = http("GET", f"{NODE1}/api/client/accounts/{ana_acc}/movements", token=ana)[1]["movements"]
check("Extracto mostra levantamento e estorno", [m["type"] for m in mov[:2]] == ["REVERSAL", "WITHDRAWAL"])
evidence["withdrawal_compensated"] = w

log("\n-- Saga: operador indisponível no depósito --")
b0 = bal(ana)
s, d = op(ana, ana_acc, "DEPOSIT", "EMOLA", "5.00", "861234999")
check("Depósito rejeitado sem alterar a conta", d.get("status") == "FAILED" and bal(ana) == b0, d.get("failure_reason"))

log("\n-- Saga: banco recusa depois de a carteira pagar -> reembolso --")
chaos(refuse_operations=True)
b0, w0 = bal(ana), wallet(ana, "MPESA", MPESA)
s, d = op(ana, ana_acc, "DEPOSIT", "MPESA", "15.00", MPESA)
chaos()
check("Depósito compensado (COMPENSATED)", d.get("status") == "COMPENSATED", d.get("failure_reason"))
check("Carteira reembolsada (saldo igual)", wallet(ana, "MPESA", MPESA) == w0)
check("Conta inalterada", bal(ana) == b0)
check("Referências de cobrança e reembolso registadas", d.get("provider_reference") and d.get("compensation_reference"))
evidence["deposit_refunded"] = d

log("\n-- Saga: nó regional cai depois de a carteira pagar -> recuperação para a frente --")
chaos(fail_operations=True)
b0, w0 = bal(ana), wallet(ana, "MPESA", MPESA)
s, d = op(ana, ana_acc, "DEPOSIT", "MPESA", "12.00", MPESA)
log(f"  HTTP {s} {d.get('status')} — {d.get('failure_reason')}")
check("Depósito fica pendente (202, PROVIDER_CONFIRMED)", s == 202 and d["status"] == "PROVIDER_CONFIRMED")
check("Carteira já debitada, conta ainda não", wallet(ana, "MPESA", MPESA) == w0 - Decimal("834.00") and bal(ana) == b0)
chaos()
wait_until(lambda: http("GET", f"{NODE1}/api/client/operations/{d['id']}", token=ana)[1]["status"] == "COMPLETED",
           timeout=60, desc="recovery concluir o crédito")
check("Recuperação automática creditou a conta", bal(ana) == b0 + Decimal("12.00"))
check("Carteira debitada uma única vez", wallet(ana, "MPESA", MPESA) == w0 - Decimal("834.00"))
evidence["deposit_forward_recovery"] = http("GET", f"{NODE1}/api/client/operations/{d['id']}", token=ana)[1]

log("\n-- Saga: nó indisponível ao debitar um levantamento --")
chaos(fail_operations=True)
b0 = bal(ana)
s, w = op(ana, ana_acc, "WITHDRAWAL", "CASH", "9.00")
chaos()
wait_until(lambda: http("GET", f"{NODE1}/api/client/operations/{w['id']}", token=ana)[1]["status"] in ("FAILED", "COMPLETED"),
           timeout=120, desc="recovery resolver o levantamento incerto")
final = http("GET", f"{NODE1}/api/client/operations/{w['id']}", token=ana)[1]
check("Levantamento incerto resolvido sem débito", final["status"] == "FAILED" and bal(ana) == b0, final.get("failure_reason"))

# ---------------------------------------------------------------- concorrência
log("\n-- 15 levantamentos em paralelo (saldo só chega para alguns) --")
b0 = bal(ana)
each = (b0 / 6).quantize(Decimal("0.01"))
with ThreadPoolExecutor(max_workers=15) as pool:
    res = list(pool.map(lambda _: op(ana, ana_acc, "WITHDRAWAL", "CASH", each), range(15)))
ok = [b for s, b in res if s == 201]
check("Só os que cabem no saldo são aceites", 0 < len(ok) <= 6, f"{len(ok)} aceites de 15")
check("Saldo final nunca negativo e coerente", bal(ana) == b0 - each * len(ok) and bal(ana) >= 0, str(bal(ana)))
s, _ = op(ana, ana_acc, "DEPOSIT", "CASH", str(each * len(ok)))     # repõe o saldo para os testes seguintes
check("Saldo reposto com depósito em numerário", s == 201 and bal(ana) == b0)

# ---------------------------------------------------------------- segurança e auditoria
log("\n-- Integridade, comprovativo e auditoria --")
svc = service_token()
msg = {"operation_id": str(uuid.uuid4()), "type": "DEPOSIT", "account_number": ana_acc, "amount": "1.00",
       "currency": "EUR", "channel": "CASH", "external_amount": None, "external_currency": None, "exchange_rate": None}
h = hashlib.sha256(json.dumps(msg, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
s, e = http("POST", f"{NODE2}/internal/operations/apply",
            {"operation_id": msg["operation_id"], "message": {**msg, "amount": "1000.00"}, "integrity_hash": h}, token=svc)
check("Mensagem adulterada (montante) rejeitada pelo nó regional (422)", s == 422, e.get("detail"))
s, e = http("POST", f"{NODE2}/internal/operations/apply",
            {"operation_id": msg["operation_id"], "message": msg, "integrity_hash": h}, token=ana)
check("Cliente não chama a API interna (403)", s == 403)
s, pdf, hdr = http("GET", f"{NODE1}/api/client/operations/{evidence['mpesa_deposit']['id']}/receipt", token=ana, raw=True)
check("Comprovativo PDF do depósito", s == 200 and pdf[:4] == b"%PDF" and hdr.get("x-gsb-nfs-path", "").startswith("receipts/"))
s, _, _ = http("GET", f"{NODE1}/api/client/operations/{evidence['mpesa_deposit']['id']}/receipt", token=bruno, raw=True)
check("Outro cliente não acede ao comprovativo (403)", s == 403)
s, ops = http("GET", f"{NODE1}/api/admin/operations", token=admin)
check("Administrador vê as operações de todos os clientes", s == 200 and len(ops) >= 10)
check("Número de telemóvel completo nunca é exposto", all("phone" not in o for o in ops))
audit = http("GET", f"{NODE1}/api/admin/audit?category=OPERATION&limit=50", token=admin)[1]
check("Operações registadas na auditoria central", any(a["action"] == "DEPOSIT_COMPLETED" for a in audit))
res = docker("exec", "gsb-node2-db", "psql", "-U", "gsb_europe", "-d", "gsb_europe", "-tAc",
             "select count(*) from cash_operations")
check("Operações gravadas na BD do Nó 2 (cash_operations)", int(res.splitlines()[-1]) > 0, res.splitlines()[-1])

save_evidence("08_depositos_levantamentos", evidence)
raise SystemExit(finish("08_depositos_levantamentos"))
