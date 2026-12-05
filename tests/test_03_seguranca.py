"""FASES 5/9 — Segurança: JWT (RS256) validado de forma independente, perfis, SHA-256 e TLS."""
import base64
import hashlib
import hmac
import json
import socket
import ssl
import urllib.error
import urllib.request
import uuid

from gsb_test_lib import (ADMIN, ANA, BRUNO, CTX, LEGACY, NODE1, NODE2, NODE3, account, check, docker, finish,
                          http, log, login, save_evidence, service_token)

log("== Teste 3: segurança ==")
ana, bruno, admin = login(ANA), login(BRUNO), login(ADMIN)
bruno_acc = account(bruno)["account_number"]
ana_acc = account(ana)["account_number"]
evidence = {}


def b64(d: bytes) -> str:
    return base64.urlsafe_b64encode(d).rstrip(b"=").decode()


def tamper_role(token: str, role: str) -> str:
    h, p, s = token.split(".")
    claims = json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))
    claims["role"] = role
    return f"{h}.{b64(json.dumps(claims).encode())}.{s}"


log("\n-- Autenticação JWT --")
for url in (f"{NODE1}/api/client/accounts", f"{NODE2}/api/accounts/mine", f"{NODE3}/api/accounts/mine"):
    status, _ = http("GET", url)
    check(f"Sem token -> 401 em {url.split('/')[2]}", status == 401)

status, who2 = http("GET", f"{NODE2}/internal/whoami", token=ana)
status3, who3 = http("GET", f"{NODE3}/internal/whoami", token=ana)
check("Nó 2 valida sozinho o JWT emitido pelo Nó 1", status == 200 and who2["validated_by"] == "node2-europe")
check("Nó 3 valida sozinho o JWT emitido pelo Nó 1", status3 == 200 and who3["validated_by"] == "node3-america")
evidence["jwt_claims_validated_by_node2"] = who2

forged = tamper_role(ana, "ADMIN")
for name, base in (("Nó 2", NODE2), ("Nó 3", NODE3)):
    status, body = http("GET", f"{base}/api/admin/accounts", token=forged)
    check(f"{name} rejeita token adulterado (role=ADMIN) -> 401", status == 401, body.get("detail", ""))
status, _ = http("GET", f"{NODE1}/api/admin/dashboard", token=forged)
check("Nó 1 rejeita token adulterado -> 401", status == 401)

# "algorithm confusion": HS256 assinado com a chave pública como segredo
pub = open(__import__("gsb_test_lib").ROOT + "/certificates/node2/jwt_public.pem", "rb").read()
h = b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
p = b64(json.dumps({"sub": "x", "role": "ADMIN", "iss": "gsb-node1-central", "aud": "global-scale-bank",
                    "exp": 9999999999, "iat": 1}).encode())
hs = f"{h}.{p}.{b64(hmac.new(pub, f'{h}.{p}'.encode(), hashlib.sha256).digest())}"
status, _ = http("GET", f"{NODE2}/api/admin/accounts", token=hs)
check("Ataque de confusão de algoritmo (HS256) rejeitado", status == 401)

expired = docker("exec", "gsb-node1-central", "python", "-c",
                 "from app.auth import issuer; print(issuer.issue(sub='x', role='ADMIN', ttl=-120))").splitlines()[-1]
status, body = http("GET", f"{NODE3}/api/admin/accounts", token=expired)
check("Token expirado rejeitado", status == 401, body.get("detail", ""))

log("\n-- Autorização (perfis ADMIN / CLIENT) --")
status, _ = http("GET", f"{NODE1}/api/admin/dashboard", token=ana)
check("Cliente não acede ao painel de administração (403)", status == 403)
status, _ = http("GET", f"{NODE2}/api/admin/accounts", token=ana)
check("Cliente não lista contas no Nó 2 (403)", status == 403)
status, _ = http("GET", f"{NODE3}/api/accounts/{bruno_acc}", token=ana)
check("Ana não lê a conta do Bruno directamente no Nó 3 (403)", status == 403)
status, _ = http("GET", f"{NODE1}/api/client/accounts/{bruno_acc}/movements", token=ana)
check("Ana não lê movimentos do Bruno via Nó 1 (403)", status == 403)
status, _ = http("POST", f"{NODE2}/internal/2pc/prepare", {"transaction_id": "x", "role": "DEBIT", "message": {},
                                                          "integrity_hash": "0" * 64}, token=ana)
check("Cliente não pode chamar o protocolo 2PC (403)", status == 403)
status, _ = http("GET", f"{NODE1}/api/admin/dashboard", token=admin)
check("Administrador acede ao painel (200)", status == 200)
status, _ = http("GET", f"{NODE1}/api/client/accounts", token=admin)
check("Administrador não usa endpoints de cliente (403)", status == 403)

log("\n-- Integridade SHA-256 das mensagens 2PC --")
svc = service_token()
tx_id = str(uuid.uuid4())
msg = {"transaction_id": tx_id, "source_account": ana_acc, "destination_account": bruno_acc, "amount": "10.00",
       "source_currency": "EUR", "exchange_rate": "1.08500000", "converted_amount": "10.85",
       "destination_currency": "USD"}
good_hash = hashlib.sha256(json.dumps(msg, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
tampered = {**msg, "amount": "1000.00"}               # atacante altera o montante, mantém o hash
before = account(ana)
status, body = http("POST", f"{NODE2}/internal/2pc/prepare", {"transaction_id": tx_id, "role": "DEBIT",
                    "message": tampered, "integrity_hash": good_hash}, token=svc)
check("Mensagem adulterada rejeitada pelo participante (422)", status == 422, body.get("detail", ""))
check("Nenhum valor reservado após mensagem adulterada", account(ana)["reserved"] == before["reserved"])
status, body = http("POST", f"{NODE2}/internal/2pc/abort", {"transaction_id": tx_id, "role": "DEBIT"}, token=svc)

log("\n-- TLS na API --")
try:
    urllib.request.urlopen("http://localhost:8443/api/health", timeout=5)
    plain_ok = True
except (urllib.error.URLError, ConnectionError, OSError):
    plain_ok = False
check("HTTP sem TLS não é aceite na porta 8443", not plain_ok)
with socket.create_connection(("localhost", 8443)) as sock:
    with CTX.wrap_socket(sock, server_hostname="localhost") as tls:
        version, cipher = tls.version(), tls.cipher()[0]
        cert = tls.getpeercert()
check("API do Nó 1 negociou TLS moderno", version in ("TLSv1.2", "TLSv1.3"), f"{version} {cipher}")
evidence["api_tls"] = {"version": version, "cipher": cipher, "subject": cert.get("subject"),
                       "subjectAltName": cert.get("subjectAltName"), "issuer": cert.get("issuer")}
bad = ssl.create_default_context()  # sem a CA do projecto -> certificado não confiável
try:
    urllib.request.urlopen(f"{NODE1}/api/health", context=bad, timeout=5)
    untrusted_ok = True
except urllib.error.URLError:
    untrusted_ok = False
check("Cliente sem a CA do projecto recusa o certificado", not untrusted_ok)

log("\n-- TLS nas bases de dados --")
status, dbs = http("GET", f"{NODE1}/api/admin/databases", token=admin)
for key in ("central", "europe", "america"):
    tls = dbs[key]["tls"]
    check(f"Ligação da aplicação à BD {key} usa TLS", tls["ssl"] is True, f"{tls['tls_version']} {tls['cipher']}")
evidence["db_tls"] = {k: dbs[k]["tls"] for k in ("central", "europe", "america")}
res = docker("exec", "gsb-node2-db", "psql", "host=node2-db sslmode=disable user=gsb_europe dbname=gsb_europe",
             "-c", "select 1", check=False)
check("BD rejeita ligações TCP sem TLS (pg_hba hostnossl reject)", "no encryption" in res or "rejects" in res,
      res.splitlines()[-1] if res else "")
evidence["db_plaintext_attempt"] = res

log("\n-- Palavras-passe e auditoria --")
res = docker("exec", "gsb-node1-db", "psql", "-U", "gsb_central", "-d", "gsb_central", "-tA", "-c",
             "select email || ' | ' || left(password_hash, 40) from users order by email limit 3")
check("Palavras-passe guardadas como hash PBKDF2-SHA256 + sal", all("pbkdf2_sha256$" in l for l in res.splitlines()))
log("    " + res.replace("\n", "\n    "))
status, chain = http("GET", f"{NODE1}/api/admin/audit/verify", token=admin)
check("Cadeia SHA-256 dos registos de auditoria íntegra", chain["valid"], f"{chain['checked']} registos")
status, events = http("GET", f"{NODE1}/api/admin/audit?category=SECURITY&limit=20", token=admin)
check("Tentativas de acesso indevido registadas na auditoria", any(e["action"] == "JWT_REJECTED" for e in events)
      or any(e["action"] == "FORBIDDEN" for e in events), f"{len(events)} eventos SECURITY")

log("\n-- Sistema legado Java também valida o JWT --")
status, _ = http("GET", f"{LEGACY}/legacy/accounts")
check("Java rejeita pedido sem JWT (401)", status == 401)
status, _ = http("GET", f"{LEGACY}/legacy/accounts", token=forged)
check("Java rejeita JWT adulterado (401)", status == 401)
status, _ = http("GET", f"{LEGACY}/legacy/accounts", token=ana)
check("Java aceita JWT válido emitido pelo Nó 1 (200)", status == 200)

save_evidence("03_seguranca", evidence)
raise SystemExit(finish("03_seguranca"))
