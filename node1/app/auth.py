"""Serviço de autenticação do Nó 1: emissão de JWT (RS256) e protecção dos endpoints."""
from fastapi import Header, HTTPException, Request

from gsb_security import JWTIssuer, JWTValidator, TokenError

from . import audit, config
from .db import fetch_one

issuer = JWTIssuer(config.JWT_PRIVATE_KEY, config.JWT_TTL_MINUTES)
validator = JWTValidator(config.JWT_PUBLIC_KEY)


def client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def current_user(request: Request, authorization: str | None = Header(default=None)) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Token JWT em falta", headers={"WWW-Authenticate": "Bearer"})
    token = authorization[7:]
    try:
        claims = validator.validate(token)
    except TokenError as exc:
        audit.log("SECURITY", "JWT_REJECTED", details={"reason": str(exc), "path": request.url.path},
                  ip=client_ip(request))
        raise HTTPException(401, str(exc), headers={"WWW-Authenticate": "Bearer"})
    if claims["role"] == "SERVICE":
        raise HTTPException(403, "Tokens de serviço não podem usar a API pública")
    user = fetch_one("SELECT id, full_name, email, role, region, status FROM users WHERE id = %s", (claims["sub"],))
    if not user or user["status"] != "ACTIVE":
        raise HTTPException(401, "Utilizador inexistente ou bloqueado")
    if user["role"] != claims["role"]:
        raise HTTPException(401, "Perfil alterado — inicie sessão novamente")
    return {**claims, "id": str(user["id"]), "token": token}


def require_role(role: str):
    def dependency(request: Request, authorization: str | None = Header(default=None)) -> dict:
        user = current_user(request, authorization)
        if user["role"] != role:
            audit.log("SECURITY", "FORBIDDEN", actor=user, details={"path": request.url.path, "required": role},
                      ip=client_ip(request))
            raise HTTPException(403, f"Acesso reservado ao perfil {role}")
        return user
    return dependency


require_admin = require_role("ADMIN")
require_client = require_role("CLIENT")
