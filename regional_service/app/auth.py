"""Validação INDEPENDENTE dos JWT neste nó regional (só com a chave pública do Nó 1)."""
from fastapi import Header, HTTPException, Request

from gsb_security import JWTValidator, TokenError

from . import audit, config

validator = JWTValidator(config.JWT_PUBLIC_KEY)


def current_claims(request: Request, authorization: str | None = Header(default=None)) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Token JWT em falta", headers={"WWW-Authenticate": "Bearer"})
    try:
        claims = validator.validate(authorization[7:])
    except TokenError as exc:
        audit.log("SECURITY", "JWT_REJECTED", details={"reason": str(exc), "path": request.url.path,
                                                        "ip": request.client.host if request.client else None})
        raise HTTPException(401, str(exc), headers={"WWW-Authenticate": "Bearer"})
    request.state.claims = claims
    return claims


def require(*roles: str):
    def dependency(request: Request, authorization: str | None = Header(default=None)) -> dict:
        claims = current_claims(request, authorization)
        if claims["role"] not in roles:
            audit.log("SECURITY", "FORBIDDEN", actor=claims,
                      details={"path": request.url.path, "required": roles})
            raise HTTPException(403, f"Perfil {claims['role']} sem permissão para esta operação")
        return claims
    return dependency
