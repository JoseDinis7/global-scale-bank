"""Biblioteca de segurança partilhada pelos três nós do Global-Scale Bank.

- Palavras-passe: PBKDF2-HMAC-SHA256 com sal aleatório (nunca texto simples).
- JWT: RS256. Só o Nó 1 possui a chave privada (emite tokens); os Nós 2 e 3
  recebem apenas a chave pública e validam os tokens de forma independente.
- Integridade: SHA-256 sobre a representação canónica (JSON ordenado) de cada
  mensagem de transacção. Os participantes recalculam o hash e rejeitam
  mensagens alteradas.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
import uuid
from decimal import ROUND_HALF_EVEN, Decimal

import jwt  # PyJWT

JWT_ISSUER = "gsb-node1-central"
JWT_AUDIENCE = "global-scale-bank"
ROLES = ("ADMIN", "CLIENT", "SERVICE")

# --------------------------------------------------------------------------- #
# Palavras-passe
# --------------------------------------------------------------------------- #
PBKDF2_ITERATIONS = 260_000


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def hash_password(password: str, *, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${_b64(salt)}${_b64(dk)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iterations, salt, digest = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), _unb64(salt), int(iterations))
        return hmac.compare_digest(_b64(dk), digest)
    except (ValueError, TypeError):
        return False


# --------------------------------------------------------------------------- #
# Valores monetários e integridade SHA-256
# --------------------------------------------------------------------------- #
CENT = Decimal("0.01")
RATE_Q = Decimal("0.00000001")


def money(value) -> Decimal:
    """Converte para Decimal com 2 casas (nunca float)."""
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_EVEN)


def canonical_json(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def sha256_hex(data) -> str:
    if not isinstance(data, (bytes, str)):
        data = canonical_json(data)
    if isinstance(data, str):
        data = data.encode()
    return hashlib.sha256(data).hexdigest()


def transaction_message(*, transaction_id, source_account, destination_account, amount,
                        source_currency, exchange_rate, converted_amount,
                        destination_currency) -> dict:
    """Mensagem canónica de uma transferência; é sobre ela que se calcula o SHA-256."""
    return {
        "transaction_id": str(transaction_id),
        "source_account": source_account,
        "destination_account": destination_account,
        "amount": f"{money(amount):.2f}",
        "source_currency": source_currency,
        "exchange_rate": f"{Decimal(str(exchange_rate)).quantize(RATE_Q):.8f}",
        "converted_amount": f"{money(converted_amount):.2f}",
        "destination_currency": destination_currency,
    }


def operation_message(*, operation_id, type, account_number, amount, currency, channel,
                      external_amount=None, external_currency=None, exchange_rate=None) -> dict:
    """Mensagem canónica de um depósito/levantamento (protegida por SHA-256 como as transferências)."""
    return {
        "operation_id": str(operation_id),
        "type": type,
        "account_number": account_number,
        "amount": f"{money(amount):.2f}",
        "currency": currency,
        "channel": channel,
        "external_amount": None if external_amount is None else f"{money(external_amount):.2f}",
        "external_currency": external_currency,
        "exchange_rate": None if exchange_rate is None else f"{Decimal(str(exchange_rate)).quantize(RATE_Q):.8f}",
    }


def integrity_hash(message: dict) -> str:
    return sha256_hex(message)


def verify_integrity(message: dict, received_hash: str) -> bool:
    return hmac.compare_digest(integrity_hash(message), received_hash or "")


def chain_hash(previous_hash: str | None, record: dict) -> str:
    """Hash encadeado para registos de auditoria (detecta alteração/remoção)."""
    return sha256_hex((previous_hash or "GENESIS") + "|" + canonical_json(record))


# --------------------------------------------------------------------------- #
# JWT (RS256)
# --------------------------------------------------------------------------- #
class TokenError(Exception):
    pass


class JWTIssuer:
    """Usado apenas no Nó 1 (detém a chave privada)."""

    def __init__(self, private_key_path: str, ttl_minutes: int = 60):
        with open(private_key_path, "rb") as fh:
            self._key = fh.read()
        self.ttl = ttl_minutes * 60
        self._service_token: tuple[str, float] | None = None

    def issue(self, *, sub: str, role: str, name: str = "", email: str = "",
              region: str | None = None, ttl: int | None = None) -> str:
        if role not in ROLES:
            raise ValueError("perfil inválido")
        now = int(time.time())
        claims = {
            "iss": JWT_ISSUER, "aud": JWT_AUDIENCE, "sub": str(sub), "role": role,
            "name": name, "email": email, "region": region,
            "iat": now, "nbf": now, "exp": now + (ttl or self.ttl), "jti": str(uuid.uuid4()),
        }
        return jwt.encode(claims, self._key, algorithm="RS256")

    def service_token(self) -> str:
        """Token de serviço (perfil SERVICE) para chamadas Nó1 -> Nós regionais."""
        if self._service_token and self._service_token[1] - time.time() > 60:
            return self._service_token[0]
        token = self.issue(sub="node1-central", role="SERVICE", name="Coordenador 2PC", ttl=600)
        self._service_token = (token, time.time() + 600)
        return token


class JWTValidator:
    """Usado nos três nós: valida assinatura RS256, emissor, audiência e expiração."""

    def __init__(self, public_key_path: str):
        with open(public_key_path, "rb") as fh:
            self._key = fh.read()

    def validate(self, token: str) -> dict:
        try:
            claims = jwt.decode(
                token, self._key, algorithms=["RS256"], audience=JWT_AUDIENCE,
                issuer=JWT_ISSUER, options={"require": ["exp", "iat", "sub", "iss", "aud"]},
            )
        except jwt.PyJWTError as exc:
            raise TokenError(f"token inválido: {exc}") from exc
        if claims.get("role") not in ROLES:
            raise TokenError("perfil desconhecido")
        return claims
