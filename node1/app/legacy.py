"""Interoperabilidade Python -> Java: cliente do sistema legado do Banco Parceiro.

O módulo Java (legacy_java/) expõe uma API HTTPS que fala XML. Aqui o Nó 1 serializa cada pedido em
XML, envia-o com um JWT (o Java valida-o sozinho com a chave pública) e converte a resposta XML para
JSON (o formato usado no resto da plataforma).

Serviços usados:
  * validação de contas e lista de contas (v1);
  * rede interbancária (v2): cotação, TCC (try/confirm/cancel), estado, extracto, envio a partir do
    parceiro, devolução, falhas simuladas e journal.
"""
from __future__ import annotations

import time
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

import httpx

from . import config
from .auth import issuer

_client = httpx.Client(verify=config.CA_FILE, timeout=httpx.Timeout(6.0, connect=2.0))


class LegacyUnavailable(Exception):
    """O sistema Java não respondeu (desligado, rede, timeout) ou respondeu 503."""


class LegacyError(Exception):
    """O sistema Java respondeu com um erro de negócio (4xx)."""

    def __init__(self, status: int, message: str, data: dict):
        self.status, self.message, self.data = status, message, data
        super().__init__(message)


def _xml_to_dict(elem: ET.Element) -> dict:
    out: dict = {}
    for child in elem:
        out[child.tag] = _xml_to_dict(child) if len(child) else (child.text or "")
    return out


def to_xml(root: str, **fields) -> str:
    body = "".join(f"<{k}>{escape(str(v if v is not None else ''))}</{k}>" for k, v in fields.items())
    return f'<?xml version="1.0" encoding="UTF-8"?><{root}>{body}</{root}>'


def call(method: str, path: str, root: str | None = None, *, token: str | None = None, **fields) -> dict:
    """Pedido XML ao sistema legado. token=None => token de serviço (perfil SERVICE) do Nó 1."""
    request_xml = to_xml(root, **fields) if root else None
    headers = {"Accept": "application/xml", "Authorization": f"Bearer {token or issuer.service_token()}",
               "X-GSB-Caller": config.NODE_NAME}
    if request_xml:
        headers["Content-Type"] = "application/xml"
    t0 = time.perf_counter()
    try:
        r = _client.request(method, config.LEGACY_URL + path, headers=headers,
                            content=request_xml.encode() if request_xml else None)
    except httpx.HTTPError as exc:
        raise LegacyUnavailable(f"Banco parceiro (Java) indisponível: {exc.__class__.__name__}") from exc
    try:
        root_el = ET.fromstring(r.content)
    except ET.ParseError as exc:
        raise LegacyUnavailable(f"Resposta XML inválida do banco parceiro: {exc}") from exc
    data = _xml_to_dict(root_el)
    result = {"http_status": r.status_code, "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
              "request_xml": request_xml, "response_xml": r.text, "response": data, "root": root_el}
    if r.status_code == 503:
        raise LegacyUnavailable(data.get("message") or "Banco parceiro indisponível (503)")
    if r.status_code >= 400:
        raise LegacyError(r.status_code, data.get("message") or f"HTTP {r.status_code}", data)
    return result


# --------------------------------------------------------------------------- v1: consulta
def validate_account(account_number: str, holder_name: str, token: str | None = None) -> dict:
    res = call("POST", "/legacy/validate-account", "validationRequest", token=token,
               accountNumber=account_number.strip(), holderName=holder_name.strip(), requestedBy=config.NODE_NAME)
    res.pop("root")
    return res


def partner_accounts(token: str | None = None) -> dict:
    res = call("GET", "/legacy/accounts", token=token)
    root = res.pop("root")
    return {"bank": root.get("bank"), "accounts": [_xml_to_dict(a) for a in root.findall("account")],
            "response_xml": res["response_xml"]}


def health() -> dict:
    try:
        r = _client.get(config.LEGACY_URL + "/legacy/health", timeout=3)
        return {"up": r.status_code == 200, **_xml_to_dict(ET.fromstring(r.content))}
    except Exception as exc:  # noqa: BLE001
        return {"up": False, "error": exc.__class__.__name__}


# --------------------------------------------------------------------------- v2: rede interbancária
def quote(to_account: str, beneficiary: str, from_account: str, amount, currency: str) -> dict:
    return _strip(call("POST", "/legacy/interbank/quote", "quoteRequest", toAccount=to_account,
                       beneficiaryName=beneficiary, fromAccount=from_account, amount=amount, currency=currency))


def try_credit(transfer_id: str, quote_id: str, to_account: str, amount, currency: str, from_account: str,
               ordering_name: str) -> dict:
    return _strip(call("POST", "/legacy/interbank/try", "creditTry", transferId=transfer_id, quoteId=quote_id,
                       toAccount=to_account, amount=amount, currency=currency, fromAccount=from_account,
                       orderingName=ordering_name))


def confirm(transfer_id: str) -> dict:
    return _strip(call("POST", "/legacy/interbank/confirm", "creditConfirm", transferId=transfer_id))


def cancel(transfer_id: str, reason: str) -> dict:
    return _strip(call("POST", "/legacy/interbank/cancel", "creditCancel", transferId=transfer_id,
                       reason=reason[:200]))


def transfer_status(transfer_id: str) -> dict:
    return _strip(call("GET", f"/legacy/interbank/transfers/{transfer_id}"))


def return_transfer(transfer_id: str, reason: str) -> dict:
    return _strip(call("POST", "/legacy/interbank/return", "returnRequest", transferId=transfer_id,
                       reason=reason[:200]))


def statement() -> dict:
    res = call("GET", "/legacy/interbank/statement")
    root = res.pop("root")
    return {"generated_at": root.get("generatedAt"), "journal": _xml_to_dict(root.find("journal")),
            "transfers": [_xml_to_dict(t) for t in root.find("transfers").findall("transfer")],
            "latency_ms": res["latency_ms"]}


def send_from_partner(from_account: str, to_account: str, amount, description: str, token: str) -> dict:
    return _strip(call("POST", "/legacy/interbank/send", "sendRequest", token=token, fromAccount=from_account,
                       toAccount=to_account, amount=amount, description=description))


def chaos(token: str, fail_confirm: bool | None = None) -> dict:
    if fail_confirm is None:
        return _strip(call("GET", "/legacy/admin/chaos", token=token))
    return _strip(call("POST", "/legacy/admin/chaos", "chaos", token=token,
                       failConfirm=str(bool(fail_confirm)).lower()))


def journal(token: str) -> dict:
    res = call("GET", "/legacy/admin/journal", token=token)
    root = res.pop("root")
    info = {c.tag: (c.text or "") for c in root if c.tag != "tail"}
    return {**info, "tail": [(line.text or "") for line in root.find("tail")]}


def _strip(res: dict) -> dict:
    res.pop("root", None)
    return res
