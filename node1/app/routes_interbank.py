"""Rede interbancária com o Banco Parceiro (Java): API do cliente, do administrador e do parceiro."""
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import audit, interbank, legacy
from .auth import client_ip, current_user, require_admin, require_client

router = APIRouter(prefix="/api", tags=["Rede interbancária"])


def _raise(exc: interbank.InterbankError):
    raise HTTPException(exc.status, exc.detail)


# --------------------------------------------------------------------------- cliente
class QuoteIn(BaseModel):
    account_number: str = Field(min_length=8, max_length=20, description="Conta GSB de origem")
    partner_account: str = Field(min_length=8, max_length=20, description="Conta no banco parceiro, ex. PRT-MZ-500001")
    beneficiary_name: str = Field(min_length=3, max_length=120, description="Nome do titular (Confirmation of Payee)")
    amount: str = Field(description="Montante na moeda da conta de origem, ex. '100.00'")


class InterbankTransferIn(QuoteIn):
    quote_id: str = Field(min_length=4, max_length=20)
    idempotency_key: str = Field(min_length=8, max_length=100)
    description: str | None = Field(default=None, max_length=140)


@router.get("/client/interbank/partner")
def partner_info(user: dict = Depends(require_client)):
    return {"bank": "Banco Parceiro (sistema legado Java)", "account_format": "PRT-PP-999999",
            "examples": ["PRT-MZ-500001", "PRT-PT-600001"],
            "fee_policy": "Comissão do parceiro: 0,3 % (mín. 0,50 · máx. 25,00) na moeda de origem",
            "aml_limit": "Transferências acima de 140 000 MZN equivalentes ficam retidas pelo compliance do parceiro",
            "protocol": "TCC (Try-Confirm-Cancel) sobre HTTPS + XML; JWT RS256 validado pelo Java",
            "simulated": True}


@router.post("/client/interbank/quote")
def quote(body: QuoteIn, request: Request, user: dict = Depends(require_client)):
    try:
        return interbank.quote(user, body.account_number, body.partner_account, body.beneficiary_name, body.amount,
                               client_ip(request))
    except interbank.InterbankError as exc:
        _raise(exc)


@router.post("/client/interbank/transfers")
def create(body: InterbankTransferIn, request: Request, user: dict = Depends(require_client)):
    try:
        t, replay = interbank.create_out(user, body.account_number, body.quote_id, body.partner_account,
                                         body.beneficiary_name, body.amount, body.idempotency_key, body.description,
                                         client_ip(request))
    except interbank.InterbankError as exc:
        _raise(exc)
    code = 200 if replay else {"COMPLETED": 201, "FAILED": 409, "COMPENSATED": 409}.get(t["status"], 202)
    return JSONResponse(status_code=code, content={**interbank.public_view(t), "idempotent_replay": replay})


@router.get("/client/interbank/transfers")
def mine(user: dict = Depends(require_client)):
    return interbank.list_for_user(user["id"])


@router.get("/client/interbank/transfers/{tid}")
def detail(tid: str, user: dict = Depends(current_user)):
    try:
        t = interbank.get(str(uuid.UUID(tid)))
    except ValueError:
        t = None
    if not t:
        raise HTTPException(404, "Transferência interbancária inexistente")
    if user["role"] != "ADMIN" and str(t["user_id"]) != user["id"]:
        audit.log("SECURITY", "ACCESS_DENIED_INTERBANK", actor=user, entity="interbank_transfer", entity_id=tid)
        raise HTTPException(403, "Não tem acesso a esta transferência")
    return interbank.public_view(t)


# --------------------------------------------------------------------------- banco parceiro -> GSB
@router.post("/interbank/inbound", include_in_schema=True)
async def inbound(request: Request):
    """Recepção de transferências enviadas pelo banco parceiro.

    Autenticação por HMAC-SHA256 (cabeçalhos X-Partner-Timestamp e X-Partner-Signature) sobre
    "timestamp\\ncorpo" com o segredo partilhado INTERBANK_HMAC_SECRET. Idempotente por partner_transfer_id.
    """
    raw = await request.body()
    try:
        code, body = await run_in_threadpool(
            interbank.receive_inbound, raw, request.headers.get("x-partner-timestamp"),
            request.headers.get("x-partner-signature"), client_ip(request))
    except interbank.InterbankError as exc:
        return JSONResponse(status_code=exc.status, content={"detail": exc.detail})
    return JSONResponse(status_code=code, content=body)


# --------------------------------------------------------------------------- administração
class SimulateIn(BaseModel):
    from_account: str = Field(min_length=8, max_length=20, description="Conta no banco parceiro")
    to_account: str = Field(min_length=8, max_length=20, description="Conta GSB de destino")
    amount: str = Field(description="Montante na moeda da conta do parceiro")
    description: str | None = Field(default=None, max_length=140)


class PartnerChaosIn(BaseModel):
    fail_confirm: bool = False


@router.get("/admin/interbank/transfers")
def all_transfers(admin: dict = Depends(require_admin)):
    return {"transfers": interbank.list_all(), "stats": interbank.stats()}


@router.post("/admin/interbank/simulate-inbound")
def simulate_inbound(body: SimulateIn, admin: dict = Depends(require_admin)):
    try:
        return interbank.simulate_inbound(admin, body.from_account, body.to_account, body.amount, body.description)
    except interbank.InterbankError as exc:
        _raise(exc)


@router.post("/admin/interbank/reconcile")
def reconcile(admin: dict = Depends(require_admin)):
    try:
        return interbank.reconcile(admin)
    except interbank.InterbankError as exc:
        _raise(exc)


@router.get("/admin/interbank/partner")
def partner_overview(admin: dict = Depends(require_admin)):
    """Contas, saldos, journal e falhas simuladas do banco parceiro (lidos do Java em XML)."""
    try:
        accounts = legacy.partner_accounts(token=admin["token"])
        journal = legacy.journal(admin["token"])
        chaos = legacy.chaos(admin["token"])["response"]
    except legacy.LegacyUnavailable as exc:
        raise HTTPException(503, str(exc))
    except legacy.LegacyError as exc:
        raise HTTPException(502, exc.message)
    return {"health": legacy.health(), "accounts": accounts["accounts"], "journal": journal,
            "chaos": {"fail_confirm": chaos.get("failConfirm") == "true"}}


@router.post("/admin/interbank/chaos")
def partner_chaos(body: PartnerChaosIn, admin: dict = Depends(require_admin)):
    try:
        res = legacy.chaos(admin["token"], body.fail_confirm)["response"]
    except legacy.LegacyUnavailable as exc:
        raise HTTPException(503, str(exc))
    audit.log("ADMIN", "PARTNER_CHAOS_SET", actor=admin, details=body.model_dump())
    return {"fail_confirm": res.get("failConfirm") == "true"}
