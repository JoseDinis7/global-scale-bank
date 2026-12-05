"""Controlador de LABORATÓRIO: liga/desliga os nós regionais (Europa, África, América).

Um "nó" é o conjunto de contentores com a etiqueta gsb.node=<nó> (aplicação, PostgreSQL primário, réplica
de outra região e membro etcd). Desligar um nó = parar todos esses contentores (falha real, não simulada).

Segurança:
  * só aceita JWT RS256 do Nó 1 com perfil ADMIN (validado com a chave pública);
  * só actua sobre contentores com a etiqueta gsb.node de um dos 3 nós — nunca sobre o Nó 1, BD central,
    NFS ou outros contentores; nunca apaga contentores nem volumes (só stop/start).
Usa o socket do Docker: é uma ferramenta de demonstração, não existiria em produção.
"""
import http.client
import json
import os
import socket
import threading
import time
from urllib.parse import quote

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel

from gsb_security import JWTValidator, TokenError

NODES = ("europa", "africa", "america")
validator = JWTValidator(os.path.join(os.environ.get("CERT_DIR", "/certs"), "jwt_public.pem"))
app = FastAPI(title="GSB — controlador de laboratório", docs_url=None, openapi_url=None)
_busy: dict[str, str] = {}
_lock = threading.Lock()


class _UnixConn(http.client.HTTPConnection):
    def __init__(self):
        super().__init__("localhost", timeout=60)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(60)
        self.sock.connect("/var/run/docker.sock")


def _docker(method: str, path: str):
    c = _UnixConn()
    try:
        c.request(method, path)
        r = c.getresponse()
        body = r.read()
        return r.status, (json.loads(body) if body and body[:1] in (b"[", b"{") else body.decode(errors="replace"))
    finally:
        c.close()


def _containers(node: str) -> list[dict]:
    flt = quote(json.dumps({"label": [f"gsb.node={node}"]}))
    status, data = _docker("GET", f"/containers/json?all=true&filters={flt}")
    if status != 200:
        raise HTTPException(502, f"Docker: HTTP {status}")
    return [{"name": c["Names"][0].lstrip("/"), "state": c["State"], "status": c["Status"]} for c in data]


def admin(authorization: str | None = Header(default=None)) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "JWT em falta")
    try:
        claims = validator.validate(authorization[7:])
    except TokenError as exc:
        raise HTTPException(401, str(exc))
    if claims.get("role") != "ADMIN":
        raise HTTPException(403, "Só o administrador pode ligar/desligar nós")
    return claims


@app.get("/nodes")
def nodes(claims: dict = Depends(admin)):
    out = {}
    for n in NODES:
        cs = _containers(n)
        running = sum(1 for c in cs if c["state"] == "running")
        out[n] = {"containers": cs, "running": running, "total": len(cs),
                  "power": "ON" if running == len(cs) and cs else "OFF" if running == 0 else "PARTIAL",
                  "busy": _busy.get(n)}
    return out


class PowerIn(BaseModel):
    on: bool


def _apply(node: str, on: bool) -> None:
    try:
        cs = _containers(node)
        # ao ligar: etcd e BD primeiro, aplicações depois; ao desligar: aplicações primeiro
        order = sorted(cs, key=lambda c: (0 if "etcd" in c["name"] else 1 if "-db" in c["name"] else 2))
        if not on:
            order = list(reversed(order))
        for c in order:
            action = "start" if on else "stop?t=3"
            if (c["state"] == "running") == on:
                continue
            _docker("POST", f"/containers/{c['name']}/{action}")
            if on and "etcd" in c["name"]:
                time.sleep(0.5)
    finally:
        with _lock:
            _busy.pop(node, None)


@app.post("/nodes/{node}/power")
def power(node: str, body: PowerIn, claims: dict = Depends(admin)):
    if node not in NODES:
        raise HTTPException(404, "Nó desconhecido (europa, africa, america)")
    with _lock:
        if node in _busy:
            raise HTTPException(409, f"O nó {node} já está a {_busy[node]}")
        _busy[node] = "ligar" if body.on else "desligar"
    print(f"[labctl] {claims.get('sub')} -> {node} {'ON' if body.on else 'OFF'}")
    threading.Thread(target=_apply, args=(node, body.on), daemon=True).start()
    return {"node": node, "action": "ON" if body.on else "OFF", "accepted": True}
