"""API do cliente (perfil CLIENT): só acede às suas próprias contas e transferências."""
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from . import audit, coordinator, legacy, mobile_money, operations, receipts, regional
from .auth import client_ip, current_user, require_client
from .db import fetch_all, fetch_one, out

router = APIRouter(prefix="/api", tags=["Cliente"])


def _regional_or_503(fn):
    try:
        return fn()
    except regional.NodeUnavailable as exc:
        raise HTTPException(503, f"{exc}. Os seus dados nessa região estão temporariamente inacessíveis.")
    except regional.RegionalError as exc:
        raise HTTPException(exc.status, exc.detail)


@router.get("/client/profile")
def profile(user: dict = Depends(require_client)):
    central = fetch_one("SELECT id, full_name, email, role, region, status, created_at, last_login_at "
                        "FROM users WHERE id = %s", (user["id"],))
    regional_profile = _regional_or_503(lambda: regional.call(user["region"], "GET", "/api/clients/me",
                                                              token=user["token"]))
    node = regional.config.REGIONS[user["region"]]
    return {"identity": out(central), "regional_profile": regional_profile,
            "home_node": {"node": node["node"], "label": node["label"], "currency": node["currency"]}}


@router.get("/client/accounts")
def my_accounts(user: dict = Depends(require_client)):
    # O JWT do PRÓPRIO cliente é reencaminhado: o nó regional valida-o de forma independente
    return _regional_or_503(lambda: regional.call(user["region"], "GET", "/api/accounts/mine", token=user["token"]))


@router.get("/client/accounts/{number}/movements")
def my_movements(number: str, user: dict = Depends(require_client)):
    region = regional.region_of_account(number)
    if not region:
        raise HTTPException(404, "Conta inexistente")
    return _regional_or_503(lambda: regional.call(region, "GET", f"/api/accounts/{number}/movements",
                                                  token=user["token"]))


@router.get("/client/dashboard")
def dashboard(user: dict = Depends(require_client)):
    accounts = _regional_or_503(lambda: regional.call(user["region"], "GET", "/api/accounts/mine",
                                                      token=user["token"]))
    recent = []
    if accounts:
        data = _regional_or_503(lambda: regional.call(
            user["region"], "GET", f"/api/accounts/{accounts[0]['account_number']}/movements",
            token=user["token"], params={"limit": 8}))
        recent = data["movements"]
    stats = fetch_one("""SELECT count(*) AS total,
                         count(*) FILTER (WHERE status='COMMITTED') AS committed,
                         count(*) FILTER (WHERE status='ABORTED') AS aborted,
                         count(*) FILTER (WHERE status NOT IN ('COMMITTED','ABORTED')) AS pending
                         FROM transactions WHERE initiated_by = %s""", (user["id"],))
    return {"accounts": accounts, "recent_movements": recent, "transfer_stats": out(stats),
            "home_node": regional.config.REGIONS[user["region"]]["label"]}


@router.get("/accounts/lookup/{number}")
def lookup_destination(number: str, user: dict = Depends(current_user)):
    """Valida a conta de destino antes de transferir (devolve apenas dados mínimos e o nome mascarado)."""
    region = regional.region_of_account(number)
    if not region:
        raise HTTPException(404, "Conta inexistente")
    acc = _regional_or_503(lambda: regional.call(region, "GET", f"/internal/accounts/{number.upper()}"))
    masked = " ".join(p[0] + "*" * (len(p) - 1) for p in acc["holder_name"].split())
    return {"account_number": acc["account_number"], "region": acc["region"], "currency": acc["currency"],
            "status": acc["status"], "holder": masked,
            "node": regional.config.REGIONS[region]["label"]}


class TransferIn(BaseModel):
    source_account: str = Field(min_length=8, max_length=20)
    destination_account: str = Field(min_length=8, max_length=20)
    amount: str = Field(description="Montante decimal em string, ex. '100.00'")
    idempotency_key: str = Field(min_length=8, max_length=100)
    description: str | None = Field(default=None, max_length=140)


@router.post("/transfers")
def create_transfer(body: TransferIn, request: Request, user: dict = Depends(require_client)):
    try:
        tx, replay = coordinator.create_transfer(user, body.source_account, body.destination_account,
                                                 body.amount, body.idempotency_key, body.description,
                                                 client_ip(request))
    except coordinator.TransferError as exc:
        raise HTTPException(exc.status, exc.detail)
    status_code = {"COMMITTED": 201, "ABORTED": 409}.get(tx["status"], 202)
    if replay:
        status_code = 200
    return JSONResponse(status_code=status_code, content={**out(tx), "idempotent_replay": replay})


def _authorize_tx(tx_id: str, user: dict) -> dict:
    tx = coordinator.get_transaction(tx_id)
    if not tx:
        raise HTTPException(404, "Transacção inexistente")
    if user["role"] == "ADMIN" or str(tx["initiated_by"]) == user["id"]:
        return tx
    # beneficiário: confirmar no nó de destino que a conta lhe pertence
    try:
        acc = regional.call(tx["destination_region"], "GET", f"/internal/accounts/{tx['destination_account']}")
        if acc["user_id"] == user["id"]:
            return tx
    except (regional.NodeUnavailable, regional.RegionalError):
        pass
    audit.log("SECURITY", "ACCESS_DENIED_TRANSACTION", actor=user, entity="transaction", entity_id=tx_id)
    raise HTTPException(403, "Não tem acesso a esta transacção")


@router.get("/transfers")
def my_transfers(user: dict = Depends(require_client)):
    rows = fetch_all("""SELECT id, source_account, destination_account, amount, source_currency, converted_amount,
                        destination_currency, exchange_rate, status, failure_reason, description, created_at,
                        completed_at FROM transactions WHERE initiated_by = %s ORDER BY created_at DESC LIMIT 200""",
                     (user["id"],))
    return out(rows)


@router.get("/transfers/{tx_id}")
def transfer_detail(tx_id: str, user: dict = Depends(current_user)):
    return out(_authorize_tx(tx_id, user))


@router.get("/transfers/{tx_id}/receipt")
def transfer_receipt(tx_id: str, user: dict = Depends(current_user)):
    tx = _authorize_tx(tx_id, user)
    if tx["status"] != "COMMITTED":
        raise HTTPException(409, f"Comprovativo disponível apenas para transferências concluídas (estado: {tx['status']})")
    pdf, nfs_path = receipts.build_receipt(out(tx))
    audit.log("TRANSFER", "RECEIPT_DOWNLOADED", actor=user, entity="transaction", entity_id=tx_id,
              details={"nfs_path": nfs_path})
    return Response(pdf, media_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="comprovativo-{tx_id}.pdf"',
        "X-GSB-NFS-Path": nfs_path or ""})


class PartnerValidateIn(BaseModel):
    account_number: str = Field(min_length=4, max_length=40)
    holder_name: str = Field(default="", max_length=120)


@router.post("/partner/validate", tags=["Interoperabilidade"])
def partner_validate(body: PartnerValidateIn, user: dict = Depends(current_user)):
    """Python -> Java: valida uma conta no sistema legado do Banco Parceiro (XML)."""
    try:
        result = legacy.validate_account(body.account_number, body.holder_name, token=user["token"])
    except legacy.LegacyUnavailable as exc:
        raise HTTPException(503, str(exc))
    except legacy.LegacyError as exc:
        raise HTTPException(exc.status if exc.status < 500 else 502, exc.message)
    audit.log("INTEROP", "PARTNER_VALIDATION", actor=user, entity="partner_account",
              entity_id=body.account_number, details={"valid": result["response"].get("valid")})
    return result


@router.get("/exchange-rates", tags=["Cliente"])
def exchange_rates(user: dict = Depends(current_user)):
    return out(fetch_all("SELECT * FROM exchange_rates ORDER BY base_currency"))


# --------------------------------------------------------------------------- #
# Depósitos e levantamentos (numerário, M-Pesa, e-Mola) — padrão Saga
# --------------------------------------------------------------------------- #
class OperationIn(BaseModel):
    account_number: str = Field(min_length=8, max_length=20)
    type: str = Field(pattern="^(DEPOSIT|WITHDRAWAL)$")
    channel: str = Field(pattern="^(CASH|MPESA|EMOLA)$")
    amount: str = Field(description="Montante na moeda da conta, ex. '50.00'")
    phone: str | None = Field(default=None, max_length=20, description="Obrigatório para MPESA/EMOLA")
    idempotency_key: str = Field(min_length=8, max_length=100)
    description: str | None = Field(default=None, max_length=140)


@router.get("/client/channels", tags=["Depósitos e levantamentos"])
def channels(user: dict = Depends(require_client)):
    return {"channels": [
        {"id": "CASH", "name": "Numerário", "detail": "Balcão ou ATM", "phone_required": False, "simulated": False},
        {"id": "MPESA", "name": "M-Pesa", "detail": "Números 84 / 85", "phone_required": True, "simulated": True},
        {"id": "EMOLA", "name": "e-Mola", "detail": "Números 86 / 87", "phone_required": True, "simulated": True}],
        "wallet_limit_mzn": str(mobile_money.LIMIT_PER_OPERATION_MZN),
        "max_operation": str(operations.MAX_OPERATION),
        "note": "M-Pesa e e-Mola são simulados neste protótipo (sem ligação aos operadores reais)."}


@router.get("/client/wallet", tags=["Depósitos e levantamentos"])
def wallet(channel: str, phone: str, user: dict = Depends(require_client)):
    """Saldo da carteira móvel SIMULADA (para acompanhar a demonstração)."""
    if channel not in mobile_money.PROVIDERS:
        raise HTTPException(422, "Canal móvel inválido")
    try:
        number = mobile_money.normalize(channel, phone)
    except mobile_money.ProviderError as exc:
        raise HTTPException(422, str(exc))
    return {"channel": channel, "phone": mobile_money.mask(number), "currency": "MZN", "simulated": True,
            "balance": f"{mobile_money.balance(channel, number):.2f}"}


@router.post("/client/operations", tags=["Depósitos e levantamentos"])
def create_operation(body: OperationIn, request: Request, user: dict = Depends(require_client)):
    try:
        op, replay = operations.create(user, body.account_number, body.type, body.channel, body.amount, body.phone,
                                       body.idempotency_key, body.description, client_ip(request))
    except operations.OperationError as exc:
        raise HTTPException(exc.status, exc.detail)
    code = 200 if replay else {"COMPLETED": 201, "FAILED": 409, "COMPENSATED": 409}.get(op["status"], 202)
    return JSONResponse(status_code=code, content={**operations.public_view(op), "idempotent_replay": replay})


@router.get("/client/operations", tags=["Depósitos e levantamentos"])
def list_operations(user: dict = Depends(require_client)):
    return operations.list_for_user(user["id"])


def _own_operation(op_id: str, user: dict) -> dict:
    op = operations.get(op_id)
    if not op:
        raise HTTPException(404, "Operação inexistente")
    if user["role"] != "ADMIN" and str(op["user_id"]) != user["id"]:
        audit.log("SECURITY", "ACCESS_DENIED_OPERATION", actor=user, entity="operation", entity_id=op_id)
        raise HTTPException(403, "Não tem acesso a esta operação")
    return op


@router.get("/client/operations/{op_id}", tags=["Depósitos e levantamentos"])
def operation_detail(op_id: str, user: dict = Depends(current_user)):
    return operations.public_view(_own_operation(op_id, user))


@router.get("/client/operations/{op_id}/receipt", tags=["Depósitos e levantamentos"])
def operation_receipt(op_id: str, user: dict = Depends(current_user)):
    op = _own_operation(op_id, user)
    if op["status"] != "COMPLETED":
        raise HTTPException(409, f"Comprovativo disponível apenas para operações concluídas (estado: {op['status']})")
    pdf, nfs_path = receipts.build_operation_receipt(operations.public_view(op))
    audit.log("OPERATION", "RECEIPT_DOWNLOADED", actor=user, entity="operation", entity_id=op_id)
    return Response(pdf, media_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="comprovativo-operacao-{op_id}.pdf"',
        "X-GSB-NFS-Path": nfs_path or ""})
