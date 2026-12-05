"""Rede interbancária com o Banco Parceiro (sistema legado Java).

* GSB -> Parceiro: cotação (Confirmation of Payee, câmbio do parceiro, comissão, AML) e TCC
  (Try-Confirm-Cancel) com compensação quando o CONFIRM não chega a tempo;
* Parceiro -> GSB: outbox do parceiro com entrega assinada (HMAC-SHA256), store-and-forward quando o
  nó de destino está em baixo, recusa com reembolso;
* journal do parceiro (event sourcing) sobrevive a um reinício; reconciliação e liquidação.
"""
import atexit
import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.request
import uuid
from decimal import Decimal

from gsb_test_lib import (ADMIN, ANA, BRUNO, CARLOS, CTX, LEGACY, NODE1, ROOT, account, check, compose, finish, http, log,
                          login, save_evidence, wait_until)

log("== Teste 9: banco parceiro — rede interbancária (TCC, outbox, reconciliação) ==")
ana, carlos, bruno, admin = login(ANA), login(CARLOS), login(BRUNO), login(ADMIN)
ana_acc, carlos_acc, bruno_acc = (account(t)["account_number"] for t in (ana, carlos, bruno))
ana_start = Decimal(account(ana)["balance"])
evidence = {}


def bal(token):
    return Decimal(account(token)["balance"])


def quote(token, acc, partner, name, amount):
    return http("POST", f"{NODE1}/api/client/interbank/quote", {
        "account_number": acc, "partner_account": partner, "beneficiary_name": name, "amount": str(amount)}, token=token)


def send(token, q, key=None):
    return http("POST", f"{NODE1}/api/client/interbank/transfers", {
        "account_number": q["account_number"], "partner_account": q["partner_account"],
        "beneficiary_name": q["beneficiary_name"], "amount": q["amount"], "quote_id": q["quote_id"],
        "idempotency_key": key or str(uuid.uuid4()), "description": "teste interbancário"}, token=token, timeout=40)


def partner():
    s, d = http("GET", f"{NODE1}/api/admin/interbank/partner", token=admin)
    assert s == 200, d
    return d


def partner_balance(number):
    return next(Decimal(a["balance"]) for a in partner()["accounts"] if a["accountNumber"] == number)


def partner_pending(number):
    return next(Decimal(a["pendingCredit"]) for a in partner()["accounts"] if a["accountNumber"] == number)


def ib(tid, token=admin):
    return http("GET", f"{NODE1}/api/client/interbank/transfers/{tid}", token=token)[1]


def chaos(fail_confirm):
    return http("POST", f"{NODE1}/api/admin/interbank/chaos", {"fail_confirm": fail_confirm}, token=admin)


def simulate(src, dst, amount):
    return http("POST", f"{NODE1}/api/admin/interbank/simulate-inbound",
                {"from_account": src, "to_account": dst, "amount": str(amount), "description": "teste"},
                token=admin, timeout=40)


def _cleanup():
    try:
        chaos(False)
    except Exception:  # noqa: BLE001
        pass
    for svc in ("legacy-java", "node2-europe", "node2-europe-b"):
        try:
            compose("start", svc)
        except Exception:  # noqa: BLE001
            pass


atexit.register(_cleanup)

# ---------------------------------------------------------------- cotação
log("\n-- Cotação: Confirmation of Payee, câmbio do parceiro, comissão, AML --")
s, q = quote(ana, ana_acc, "PRT-MZ-500001", "Eduardo Nhaca", "100.00")
log(f"  HTTP {s} valid={q.get('valid')} {q.get('name_check')} {q.get('amount')} EUR -> {q.get('credit_amount')} "
    f"{q.get('partner_currency')} @ {q.get('rate')} comissão={q.get('fee')} total={q.get('total_debit')}")
check("Cotação válida com titular confirmado (MATCH)", s == 200 and q["valid"] and q["name_check"] == "MATCH")
check("Taxa e montante calculados pelo PARCEIRO (69.20 MZN/EUR)", q["rate"] == "69.200000"
      and q["credit_amount"] == "6920.00", f"{q['credit_amount']} MZN")
check("Comissão mínima 0.50 EUR; total = montante + comissão", q["fee"] == "0.50" and q["total_debit"] == "100.50")
check("A cotação mostra as mensagens XML trocadas", "<quoteRequest>" in q["request_xml"] and "<quote>" in q["response_xml"])
evidence["quote"] = {k: v for k, v in q.items() if k not in ("request_xml",)}
s, q2 = quote(ana, ana_acc, "PRT-MZ-500001", "Eduardo", "10.00")
check("Só o primeiro nome -> CLOSE_MATCH com sugestão mascarada", s == 200 and q2["valid"] and q2["name_check"] == "CLOSE_MATCH"
      and q2["holder_hint"] == "Eduardo N.", q2.get("reason"))
s, q3 = quote(ana, ana_acc, "PRT-MZ-500001", "Maria Santos", "10.00")
check("Nome errado -> NO_MATCH, transferência não permitida", s == 200 and not q3["valid"] and q3["name_check"] == "NO_MATCH",
      q3.get("reason"))
s, q4 = quote(ana, ana_acc, "PRT-US-700001", "Helen Carter", "10.00")
check("Conta bloqueada no parceiro recusada", s == 200 and not q4["valid"], q4.get("reason"))
s, q5 = quote(ana, ana_acc, "PRT-MZ-999999", "Alguém", "10.00")
check("Conta desconhecida no parceiro recusada", s == 200 and not q5["valid"], q5.get("reason"))
s, d = quote(ana, ana_acc, "XYZ-1", "Eduardo Nhaca", "10.00")
check("Formato de conta inválido -> 422", s == 422, str(d.get("detail")))
s, q6 = quote(carlos, carlos_acc, "PRT-PT-600001", "Gustavo Ferreira", "2100.00")
check("Controlo AML do parceiro: 2100 EUR (> 140 000 MZN) retido", s == 200 and not q6["valid"] and "AML" in q6["reason"],
      q6.get("reason"))
s, d = quote(ana, bruno_acc, "PRT-MZ-500001", "Eduardo Nhaca", "10.00")
check("Cliente não envia a partir da conta de outro cliente (403)", s == 403)

# ---------------------------------------------------------------- envio com sucesso (TCC)
log("\n-- Envio GSB -> Parceiro (TCC: TRY -> débito -> CONFIRM) --")
a0, e0 = bal(ana), partner_balance("PRT-MZ-500001")
key = str(uuid.uuid4())
s, t = send(ana, q, key)
log(f"  HTTP {s} {t.get('status')} ref={t.get('partner_reference')} debitado={t.get('total')} EUR "
    f"creditado={t.get('partner_amount')} {t.get('partner_currency')}")
check("Transferência interbancária concluída", s == 201 and t["status"] == "COMPLETED", t.get("failure_reason") or "")
check("Conta da Ana debitada em montante + comissão (100.50 EUR)", bal(ana) == a0 - Decimal("100.50"))
check("Conta do Eduardo no parceiro creditada em 6920.00 MZN", partner_balance("PRT-MZ-500001") == e0 + Decimal("6920.00"))
check("Hash SHA-256 da mensagem registado", len(t.get("integrity_hash") or "") == 64)
s, mv = http("GET", f"{NODE1}/api/client/accounts/{ana_acc}/movements", token=ana)
m = next((x for x in mv["movements"] if x.get("global_tx_id") == t["id"]), None)
check("Extracto regional mostra a transferência para o parceiro", m is not None and m["counterparty_account"] == "PRT-MZ-500001",
      m and m["description"])
s, t2 = send(ana, q, key)
check("Repetição (mesma idempotency_key) devolve a mesma transferência sem novo débito",
      s == 200 and t2["id"] == t["id"] and t2["idempotent_replay"] and bal(ana) == a0 - Decimal("100.50"))
s, t3 = send(ana, q)
check("Cotação só pode ser usada uma vez (nova chave, mesma cotação -> recusada sem débito)",
      t3.get("status") == "FAILED" and bal(ana) == a0 - Decimal("100.50"), t3.get("failure_reason"))
evidence["out_completed"] = t

s, qe = quote(ana, ana_acc, "PRT-PT-600001", "gustavo ferreira", "50.00")
s, te = send(ana, qe)
check("Mesma moeda (EUR -> conta EUR do parceiro): taxa 1, nome sem acentos/maiúsculas aceite",
      te.get("status") == "COMPLETED" and te["partner_amount"] == "50.00" and qe["name_check"] == "MATCH")

log("\n-- Saldo insuficiente: o débito falha e a reserva no parceiro é CANCELADA --")
b0 = bal(bruno)
too_much = min(Decimal(account(bruno)["available"]) + 50, Decimal("2000"))   # acima do saldo, abaixo do limite AML
s, qb = quote(bruno, bruno_acc, "PRT-MZ-500002", "Fatima Mussa", f"{too_much:.2f}")
check("Cotação indica saldo insuficiente", qb["valid"] and not qb["sufficient_funds"])
s, tb = send(bruno, qb)
check("Transferência rejeitada sem débito", tb.get("status") == "FAILED" and bal(bruno) == b0, tb.get("failure_reason"))
check("Nenhum crédito ficou reservado no parceiro (reserva cancelada)", partner_pending("PRT-MZ-500002") == 0)

# ---------------------------------------------------------------- falha no CONFIRM -> recuperação
log("\n-- Parceiro falha no CONFIRM depois do débito -> recuperação automática --")
chaos(True)
a0, e0 = bal(ana), partner_balance("PRT-MZ-500001")
s, qc = quote(ana, ana_acc, "PRT-MZ-500001", "Eduardo Nhaca", "10.00")
s, tc = send(ana, qc)
log(f"  HTTP {s} {tc.get('status')} — {tc.get('failure_reason')}")
check("Estado BANK_DEBITED (202): débito feito, confirmação pendente", s == 202 and tc["status"] == "BANK_DEBITED")
check("Crédito RESERVADO no parceiro mas ainda não aplicado",
      partner_pending("PRT-MZ-500001") == Decimal("692.00") and partner_balance("PRT-MZ-500001") == e0)
chaos(False)
wait_until(lambda: ib(tc["id"])["status"] == "COMPLETED", timeout=60, desc="CONFIRM pela recuperação")
check("Recuperação concluiu o CONFIRM; crédito aplicado exactamente uma vez",
      partner_balance("PRT-MZ-500001") == e0 + Decimal("692.00") and bal(ana) == a0 - Decimal("10.50"))

# ---------------------------------------------------------------- parceiro em baixo + persistência do journal
log("\n-- Parceiro desligado no TRY; journal (event sourcing) sobrevive ao reinício --")
before = {a["accountNumber"]: a["balance"] for a in partner()["accounts"]}
entries_before = int(partner()["journal"]["entries"])
s, qd = quote(ana, ana_acc, "PRT-MZ-500001", "Eduardo Nhaca", "5.00")
a0 = bal(ana)
compose("stop", "legacy-java")
s, td = send(ana, qd)
check("Parceiro indisponível no TRY -> FAILED, nada debitado", td.get("status") == "FAILED" and bal(ana) == a0,
      td.get("failure_reason"))
s, d = quote(ana, ana_acc, "PRT-MZ-500001", "Eduardo Nhaca", "5.00")
check("Cotação com o parceiro desligado -> 503", s == 503, str(d.get("detail")))
compose("start", "legacy-java")
wait_until(lambda: http("GET", f"{NODE1}/api/admin/interbank/partner", token=admin)[0] == 200, timeout=90,
           desc="banco parceiro de volta")
p = partner()
after = {a["accountNumber"]: a["balance"] for a in p["accounts"]}
check("Saldos do parceiro reconstruídos a partir do journal após reinício", after == before, json.dumps(after))
check("Journal íntegro (cadeia SHA-256) e com os mesmos eventos",
      p["journal"]["intact"] == "true" and int(p["journal"]["entries"]) >= entries_before,
      f"{p['journal']['entries']} eventos")

# ---------------------------------------------------------------- Parceiro -> GSB
log("\n-- Parceiro -> GSB: outbox + mensagem assinada (HMAC-SHA256) --")
a0, e0 = bal(ana), partner_balance("PRT-MZ-500001")
s, r = simulate("PRT-MZ-500001", ana_acc, "5000.00")
pt, gt = r["partner_transfer"], r["gsb_transfer"]
log(f"  {pt['id']}: parceiro {pt['state']} · GSB {gt and gt['status']} {gt and gt['total']} EUR @ {gt and gt['exchange_rate']}")
check("Entregue pelo parceiro e creditada no GSB", pt["state"] == "DELIVERED" and gt and gt["status"] == "COMPLETED")
check("Câmbio MZN -> EUR do GSB aplicado (5000 MZN = 71.94 EUR)", gt["total"] == "71.94" and bal(ana) == a0 + Decimal("71.94"))
check("Ordenante debitado no parceiro", partner_balance("PRT-MZ-500001") == e0 - Decimal("5000.00"))
evidence["in_completed"] = r

s, r = simulate("PRT-MZ-500001", "GSB-EU-999999", "100.00")
check("Conta GSB inexistente -> recusada pelo GSB e reembolsada pelo parceiro",
      r["partner_transfer"]["state"] == "REFUNDED" and partner_balance("PRT-MZ-500001") == e0 - Decimal("5000.00"),
      r["partner_transfer"]["reason"])

log("\n-- Store-and-forward: região de destino (as duas réplicas do Nó 2) em baixo --")
c0 = bal(carlos)
compose("stop", "node2-europe", "node2-europe-b")
s, r = simulate("PRT-MZ-500002", carlos_acc, "1000.00")
pt = r["partner_transfer"]
check("Nó 2 em baixo -> mensagem fica na OUTBOX do parceiro (já debitada no parceiro)",
      pt["state"] == "PENDING_DELIVERY", pt.get("lastError"))
compose("start", "node2-europe", "node2-europe-b")
wait_until(lambda: http("GET", f"{NODE1}/api/client/accounts", token=carlos)[0] == 200, timeout=120, desc="Nó 2 de volta")
wait_until(lambda: next(t for t in http("GET", f"{NODE1}/api/admin/interbank/transfers", token=admin)[1]["transfers"]
                        if t["idempotency_key"] == pt["id"])["status"] == "COMPLETED", timeout=90,
           desc="reentrega da outbox")
check("Outbox reentregou quando o Nó 2 voltou; Carlos creditado (1000 MZN = 14.39 EUR)",
      bal(carlos) == c0 + Decimal("14.39"))

# ---------------------------------------------------------------- segurança
log("\n-- Segurança do canal interbancário --")
secret = next(line.split("=", 1)[1].strip() for line in open(os.path.join(ROOT, ".env"), encoding="utf-8")
              if line.startswith("INTERBANK_HMAC_SECRET="))


def inbound(body: dict, ts=None, sign_with=secret):
    raw = json.dumps(body).encode()
    ts = str(ts or int(time.time()))
    sig = "sha256=" + hmac.new(sign_with.encode(), ts.encode() + b"\n" + raw, hashlib.sha256).hexdigest()
    return _post(raw, ts, sig)


def _post(raw, ts, sig):
    req = urllib.request.Request(f"{NODE1}/api/interbank/inbound", data=raw, method="POST", headers={
        "Content-Type": "application/json", "X-Partner-Timestamp": ts, "X-Partner-Signature": sig})
    try:
        with urllib.request.urlopen(req, context=CTX, timeout=20) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


fake = {"partner_transfer_id": "PRT-TX-0000000001", "from_account": "PRT-MZ-500001", "from_holder": "Atacante",
        "to_account": ana_acc, "amount": "999.00", "currency": "MZN", "description": "fraude"}
s, d = inbound(fake, sign_with="segredo-errado-0123456789")
check("Assinatura HMAC inválida -> 401 (nada creditado)", s == 401, d.get("detail"))
s, d = inbound(fake, ts=int(time.time()) - 3600)
check("Mensagem com 1 h (fora da janela anti-replay) -> 401", s == 401, d.get("detail"))
done = evidence["in_completed"]["partner_transfer"]
a0 = bal(ana)
s, d = inbound({"partner_transfer_id": done["id"], "from_account": done["partnerAccount"], "from_holder": done["counterpartyName"],
                "to_account": ana_acc, "amount": done["amount"], "currency": done["currency"], "description": ""})
check("Reenvio de uma transferência já entregue é idempotente (sem novo crédito)",
      s == 200 and d["gsb_reference"] == evidence["in_completed"]["gsb_transfer"]["id"] and bal(ana) == a0)
s, body, _ = http("POST", f"{LEGACY}/legacy/interbank/try", "<creditTry><transferId>abcdefgh-1</transferId></creditTry>",
                  token=ana, raw=True)
check("Java recusa TRY com JWT de CLIENTE (403) — só SERVICE", s == 403, body.decode()[-80:])
s, body, _ = http("POST", f"{LEGACY}/legacy/interbank/confirm", "<x/>", raw=True)
check("Java recusa pedidos sem JWT (401)", s == 401)

# ---------------------------------------------------------------- expiração da reserva -> estorno
log("\n-- Parceiro indisponível > 2 min: a reserva TCC expira -> estorno no GSB (demora ~2 min) --")
a0 = bal(ana)
chaos(True)
s, qx = quote(ana, ana_acc, "PRT-MZ-500001", "Eduardo Nhaca", "20.00")
s, tx = send(ana, qx)
check("Débito feito e CONFIRM pendente", tx.get("status") == "BANK_DEBITED" and bal(ana) == a0 - Decimal("20.50"))
t0 = time.time()
wait_until(lambda: partner_pending("PRT-MZ-500001") == 0, timeout=200, interval=5, desc="expiração da reserva no parceiro")
check("Enquanto o parceiro está indisponível o GSB mantém o débito e continua a tentar o CONFIRM",
      ib(tx["id"])["status"] == "BANK_DEBITED", f"reserva expirou ao fim de {time.time() - t0:.0f} s")
chaos(False)   # o parceiro volta: o CONFIRM seguinte responde EXPIRED (409) e o GSB compensa
wait_until(lambda: ib(tx["id"])["status"] == "COMPENSATED", timeout=60, desc="estorno")
final = ib(tx["id"])
log(f"  compensada em {time.time() - t0:.0f} s — {final['failure_reason']}")
check("Reserva expirou no parceiro e o GSB estornou montante + comissão",
      final["status"] == "COMPENSATED" and bal(ana) == a0, final["failure_reason"])
check("Parceiro não creditou (sem reserva pendente)", partner_pending("PRT-MZ-500001") == 0)

# ---------------------------------------------------------------- reconciliação
log("\n-- Reconciliação e liquidação --")
s, rec = http("POST", f"{NODE1}/api/admin/interbank/reconcile", token=admin, timeout=40)
log(f"  {rec['summary']} · liquidação {rec['settlement']}")
check("Livros do GSB e do parceiro consistentes (0 divergências)", s == 200 and rec["consistent"], json.dumps(rec["summary"]))
cur = {x["currency"]: x for x in rec["settlement"]}
check("Posição líquida calculada por moeda (EUR a pagar, MZN a receber)",
      Decimal(cur["EUR"]["gsb_owes_partner"]) > 0 and Decimal(cur["MZN"]["partner_owes_gsb"]) >= Decimal("6000"))
s, cross = http("POST", f"{NODE1}/api/admin/nfs/cross-check?path={rec['nfs_path']}", token=admin)
check("Relatório de reconciliação no NFS, legível pelos 3 nós",
      rec["nfs_path"] and all(c.get("exists") for c in cross.values()), rec["nfs_path"])
evidence["reconciliation"] = {k: rec[k] for k in ("summary", "settlement", "nfs_path", "sha256", "partner_journal")}
s, aud = http("GET", f"{NODE1}/api/admin/audit?category=INTERBANK&limit=50", token=admin)
check("Auditoria regista a rede interbancária (categoria INTERBANK)", s == 200 and len(aud) > 5, f"{len(aud)} registos")

# repor o saldo da Ana (para as suites seguintes / Postman)
diff = ana_start - bal(ana)
if diff > 0:
    http("POST", f"{NODE1}/api/client/operations", {"account_number": ana_acc, "type": "DEPOSIT", "channel": "CASH",
                                                    "amount": f"{diff:.2f}", "idempotency_key": str(uuid.uuid4())}, token=ana)
elif diff < 0:
    http("POST", f"{NODE1}/api/client/operations", {"account_number": ana_acc, "type": "WITHDRAWAL", "channel": "CASH",
                                                    "amount": f"{-diff:.2f}", "idempotency_key": str(uuid.uuid4())}, token=ana)
log(f"\n  (saldo da Ana reposto para {bal(ana)} EUR)")
save_evidence("09_banco_parceiro", evidence)
raise SystemExit(finish("09_banco_parceiro"))
