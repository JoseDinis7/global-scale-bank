"""Autenticação e registo de clientes."""
import re
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from gsb_security import hash_password, verify_password

from . import audit, regional
from .auth import client_ip, current_user, issuer
from .db import fetch_one, out, pool

router = APIRouter(prefix="/api/auth", tags=["Autenticação"])
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class LoginIn(BaseModel):
    email: str = Field(max_length=160)
    password: str = Field(max_length=128)


class RegisterIn(BaseModel):
    full_name: str = Field(min_length=3, max_length=120)
    email: str = Field(max_length=160)
    password: str = Field(min_length=8, max_length=128)
    region: str = Field(pattern="^(EUROPE|AMERICA|AFRICA)$")


def validate_password_strength(pw: str) -> None:
    if not (re.search(r"[A-Z]", pw) and re.search(r"[a-z]", pw) and re.search(r"\d", pw)):
        raise HTTPException(422, "A palavra-passe deve ter maiúsculas, minúsculas e algarismos (mín. 8)")


@router.post("/login")
def login(body: LoginIn, request: Request):
    ip = client_ip(request)
    user = fetch_one("SELECT * FROM users WHERE email = %s", (body.email.strip().lower(),))
    if not user or not verify_password(body.password, user["password_hash"]):
        audit.log("AUTH", "LOGIN_FAILED", details={"email": body.email}, ip=ip)
        raise HTTPException(401, "Credenciais inválidas")
    if user["status"] != "ACTIVE":
        audit.log("AUTH", "LOGIN_BLOCKED_USER", entity="user", entity_id=str(user["id"]), ip=ip)
        raise HTTPException(403, "Utilizador bloqueado. Contacte o administrador.")
    token = issuer.issue(sub=str(user["id"]), role=user["role"], name=user["full_name"],
                         email=user["email"], region=user["region"])
    with pool.connection() as conn:
        conn.execute("UPDATE users SET last_login_at = now() WHERE id = %s", (user["id"],))
    audit.log("AUTH", "LOGIN_SUCCESS", actor={"sub": str(user["id"]), "role": user["role"]},
              entity="user", entity_id=str(user["id"]), ip=ip)
    return {"access_token": token, "token_type": "Bearer", "expires_in": issuer.ttl,
            "user": out({k: user[k] for k in ("id", "full_name", "email", "role", "region")})}


def create_client(full_name: str, email: str, password: str, region: str, initial_deposit,
                  actor: dict | None, ip: str | None) -> dict:
    """Cria a identidade no Nó 1 e o perfil + conta no nó da região (com compensação se falhar)."""
    email = email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(422, "Email inválido")
    validate_password_strength(password)
    if fetch_one("SELECT 1 FROM users WHERE email = %s", (email,)):
        raise HTTPException(409, "Já existe um utilizador com esse email")
    user_id = str(uuid.uuid4())
    with pool.connection() as conn:
        conn.execute("INSERT INTO users (id, full_name, email, password_hash, role, region) "
                     "VALUES (%s,%s,%s,%s,'CLIENT',%s)", (user_id, full_name.strip(), email,
                                                          hash_password(password), region))
    try:
        account = regional.call(region, "POST", "/internal/clients",
                                json={"user_id": user_id, "full_name": full_name.strip(), "email": email,
                                      "initial_deposit": str(initial_deposit)})
    except (regional.NodeUnavailable, regional.RegionalError) as exc:
        with pool.connection() as conn:   # compensação: desfaz a identidade criada
            conn.execute("DELETE FROM users WHERE id = %s", (user_id,))
        audit.log("ADMIN", "CLIENT_CREATION_FAILED", actor=actor, details={"email": email, "error": str(exc)}, ip=ip)
        raise HTTPException(503, f"Não foi possível criar a conta na região {region}: {exc}")
    audit.log("ADMIN" if actor else "AUTH", "CLIENT_REGISTERED", actor=actor or {"sub": user_id, "role": "CLIENT"},
              entity="user", entity_id=user_id, ip=ip,
              details={"region": region, "account": account["account_number"]})
    return {"user_id": user_id, "email": email, "region": region, "account": account}


@router.post("/register", status_code=201)
def register(body: RegisterIn, request: Request):
    return create_client(body.full_name, body.email, body.password, body.region, "0", None, client_ip(request))


@router.get("/me")
def me(user: dict = Depends(current_user)):
    return {k: user.get(k) for k in ("id", "name", "email", "role", "region", "exp")}
