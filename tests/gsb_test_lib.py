"""Utilitários dos testes (apenas biblioteca padrão — não é preciso instalar nada).

Os testes falam com os nós por HTTPS verificando o certificado com a CA do projecto
(certificates/ca/ca.crt) e usam o Docker CLI para inspeccionar/desligar contentores.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from decimal import Decimal

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CA = os.path.join(ROOT, "certificates", "ca", "ca.crt")
NODE1 = os.environ.get("GSB_NODE1", "https://localhost:8443")
NODE2 = os.environ.get("GSB_NODE2", "https://localhost:8444")
NODE3 = os.environ.get("GSB_NODE3", "https://localhost:8445")
LEGACY = os.environ.get("GSB_LEGACY", "https://localhost:8446")
EVID_DIR = os.path.join(ROOT, "tests", "evidencias")
CTX = ssl.create_default_context(cafile=CA)

ADMIN = ("admin@gsb.local", "Admin@2026")
ANA = ("ana.silva@gsb.local", "Cliente@2026")        # Europa  GSB-EU-100001 (EUR)
CARLOS = ("carlos.mendes@gsb.local", "Cliente@2026")  # Europa  GSB-EU-100002 (EUR)
BRUNO = ("bruno.costa@gsb.local", "Cliente@2026")     # América GSB-US-200001 (USD)
DIANA = ("diana.lopes@gsb.local", "Cliente@2026")     # América GSB-US-200002 (USD)

_results: list[tuple[str, bool, str]] = []
_log_lines: list[str] = []


def log(msg: str = "") -> None:
    print(msg)
    _log_lines.append(msg)


def http(method: str, url: str, body=None, token: str | None = None, raw: bool = False, timeout=20):
    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        if isinstance(body, (bytes, str)):
            data = body.encode() if isinstance(body, str) else body
            headers["Content-Type"] = "application/xml"
        else:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, context=CTX, timeout=timeout) as r:
            payload = r.read()
            status, hdrs = r.status, {k.lower(): v for k, v in r.headers.items()}
    except urllib.error.HTTPError as e:
        payload, status, hdrs = e.read(), e.code, {k.lower(): v for k, v in e.headers.items()}
    if raw:
        return status, payload, hdrs
    try:
        return status, json.loads(payload or b"null")
    except json.JSONDecodeError:
        return status, payload.decode(errors="replace")


def login(creds) -> str:
    status, body = http("POST", f"{NODE1}/api/auth/login", {"email": creds[0], "password": creds[1]})
    assert status == 200, f"login {creds[0]} falhou: {status} {body}"
    return body["access_token"]


def balance(token: str) -> Decimal:
    status, accs = http("GET", f"{NODE1}/api/client/accounts", token=token)
    assert status == 200, f"contas: {status} {accs}"
    return Decimal(accs[0]["balance"])


def account(token: str) -> dict:
    status, accs = http("GET", f"{NODE1}/api/client/accounts", token=token)
    assert status == 200, f"contas: {status} {accs}"
    return accs[0]


def transfer(token, src, dst, amount, key=None, desc="teste automático"):
    return http("POST", f"{NODE1}/api/transfers", {
        "source_account": src, "destination_account": dst, "amount": str(amount),
        "idempotency_key": key or f"test-{uuid.uuid4()}", "description": desc}, token=token)


def docker(*args, check=True, timeout=180) -> str:
    r = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout,
                       encoding="utf-8", errors="replace")
    if check and r.returncode != 0:
        raise RuntimeError(f"docker {' '.join(args)}: {r.stderr.strip()}")
    return (r.stdout + r.stderr).strip()


def compose(*args, timeout=300) -> str:
    return docker("compose", "-f", os.path.join(ROOT, "docker-compose.yml"), *args, timeout=timeout)


def service_token() -> str:
    """Token SERVICE emitido DENTRO do Nó 1 (só ele tem a chave privada)."""
    return docker("exec", "gsb-node1-central", "python", "-c",
                  "from app.auth import issuer; print(issuer.service_token())").splitlines()[-1]


def wait_until(fn, timeout=90, interval=2, desc="condição"):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if fn():
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(interval)
    raise AssertionError(f"timeout à espera de: {desc}")


def check(name: str, condition: bool, detail: str = "") -> bool:
    _results.append((name, bool(condition), detail))
    log(f"  [{'PASSOU' if condition else 'FALHOU'}] {name}" + (f" — {detail}" if detail else ""))
    return bool(condition)


def save_evidence(name: str, data) -> str:
    os.makedirs(EVID_DIR, exist_ok=True)
    path = os.path.join(EVID_DIR, f"{name}.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False, default=str)
    return path


def finish(suite: str) -> int:
    ok = sum(1 for _, passed, _ in _results if passed)
    log(f"\n== {suite}: {ok}/{len(_results)} verificações passaram ==")
    os.makedirs(EVID_DIR, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(os.path.join(EVID_DIR, f"{suite}.log"), "w", encoding="utf-8") as fh:
        fh.write(f"# {suite} — executado em {stamp}\n\n" + "\n".join(_log_lines) + "\n")
    return 0 if ok == len(_results) else 1


if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
