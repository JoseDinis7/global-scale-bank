"""FASES 4/6/11 — Registo de clientes e funções do administrador."""
import uuid

from gsb_test_lib import ADMIN, NODE1, check, finish, http, log, login, save_evidence

log("== Teste 7: administração e registo ==")
admin = login(ADMIN)
suffix = uuid.uuid4().hex[:6]

log("\n-- Auto-registo de cliente (América) --")
email = f"novo.{suffix}@gsb.local"
status, reg = http("POST", f"{NODE1}/api/auth/register",
                   {"full_name": "Novo Cliente", "email": email, "password": "Segura2026", "region": "AMERICA"})
check("Registo cria identidade no Nó 1 e conta no Nó 3", status == 201 and reg["account"]["account_number"]
      .startswith("GSB-US-"), reg.get("account", {}).get("account_number"))
status, _ = http("POST", f"{NODE1}/api/auth/register",
                 {"full_name": "Duplicado", "email": email, "password": "Segura2026", "region": "EUROPE"})
check("Email duplicado rejeitado (409)", status == 409)
status, _ = http("POST", f"{NODE1}/api/auth/register",
                 {"full_name": "Fraca", "email": f"f.{suffix}@gsb.local", "password": "abcdefgh", "region": "EUROPE"})
check("Palavra-passe fraca rejeitada (422)", status == 422)
token = login((email, "Segura2026"))
status, accs = http("GET", f"{NODE1}/api/client/accounts", token=token)
check("Novo cliente vê a sua conta (saldo 0.00 USD)", status == 200 and accs[0]["balance"] == "0.00"
      and accs[0]["currency"] == "USD")

log("\n-- Administrador cria cliente com depósito inicial (Europa) --")
status, c = http("POST", f"{NODE1}/api/admin/clients", {"full_name": "Cliente Admin", "email": f"adm.{suffix}@gsb.local",
                 "password": "Segura2026", "region": "EUROPE", "initial_deposit": "250.00"}, token=admin)
check("Cliente + conta criados com depósito inicial", status == 201 and c["account"]["balance"] == "250.00",
      c.get("account", {}).get("account_number"))
status, _ = http("PATCH", f"{NODE1}/api/admin/clients/{c['user_id']}", {"full_name": "Cliente Editado"}, token=admin)
status, clients = http("GET", f"{NODE1}/api/admin/clients", token=admin)
edited = next(x for x in clients["clients"] if x["id"] == c["user_id"])
check("Edição do cliente propagada ao Nó 1 e ao nó regional", edited["full_name"] == "Cliente Editado"
      and edited["account_number"] == c["account"]["account_number"])

log("\n-- Bloquear / activar utilizador --")
status, _ = http("PATCH", f"{NODE1}/api/admin/users/{reg['user_id']}", {"status": "BLOCKED"}, token=admin)
status, body = http("POST", f"{NODE1}/api/auth/login", {"email": email, "password": "Segura2026"})
check("Utilizador bloqueado não inicia sessão (403)", status == 403)
status, _ = http("GET", f"{NODE1}/api/client/accounts", token=token)
check("Token já emitido deixa de funcionar após bloqueio (401)", status == 401)
http("PATCH", f"{NODE1}/api/admin/users/{reg['user_id']}", {"status": "ACTIVE"}, token=admin)
check("Após activação volta a iniciar sessão", http("POST", f"{NODE1}/api/auth/login",
                                                     {"email": email, "password": "Segura2026"})[0] == 200)

log("\n-- Painel do administrador --")
status, dash = http("GET", f"{NODE1}/api/admin/dashboard", token=admin)
check("Dashboard: clientes, contas e transacções", status == 200 and dash["clients"] >= 6 and dash["accounts"] >= 6,
      f"clientes={dash['clients']} contas={dash['accounts']} tx={dash['transactions']}")
for path in ("accounts", "transactions", "transactions?status=COMMITTED", "transactions?status=ABORTED",
             "alerts", "audit", "users", "databases", "nodes", "nfs/files", "partner/accounts", "audit/regional/EUROPE"):
    status, _ = http("GET", f"{NODE1}/api/admin/{path}", token=admin)
    check(f"GET /api/admin/{path}", status == 200)
save_evidence("07_dashboard_admin", dash)
raise SystemExit(finish("07_administracao"))
