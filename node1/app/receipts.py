"""Comprovativo de transferência em PDF (também arquivado no NFS em receipts/AAAA/MM/DD/)."""
import io

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

import gsb_nfs


def _fmt(v) -> str:
    return "-" if v is None else str(v)


def build_receipt(tx: dict) -> tuple[bytes, str | None]:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    w, h = A4
    c.setFillColor(colors.HexColor("#0b2545"))
    c.rect(0, h - 38 * mm, w, 38 * mm, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 20)
    c.drawString(20 * mm, h - 20 * mm, "Global-Scale Bank")
    c.setFont("Helvetica", 11)
    c.drawString(20 * mm, h - 28 * mm, "Comprovativo de Transferência Distribuída (2PC)")

    status = tx["status"]
    c.setFillColor(colors.HexColor("#198754") if status == "COMMITTED" else colors.HexColor("#dc3545"))
    c.setFont("Helvetica-Bold", 14)
    c.drawString(20 * mm, h - 52 * mm, "TRANSFERÊNCIA CONCLUÍDA" if status == "COMMITTED" else f"ESTADO: {status}")

    rows = [
        ("ID da transacção", tx["id"]),
        ("Data do pedido", _fmt(tx["created_at"])[:19].replace("T", " ") + " UTC"),
        ("Data de conclusão", _fmt(tx.get("completed_at"))[:19].replace("T", " ")),
        ("Ordenante", f"{tx.get('initiated_by_name', '')}"),
        ("Conta de origem", f"{tx['source_account']}  ({tx['source_region']})"),
        ("Conta de destino", f"{tx['destination_account']}  ({tx.get('destination_region')})"),
        ("Montante debitado", f"{tx['amount']} {tx['source_currency']}"),
        ("Taxa de câmbio", f"{_fmt(tx.get('exchange_rate'))}" + ("  (VALOR DE DEMONSTRAÇÃO)" if tx.get("rate_is_demo") else "")),
        ("Montante creditado", f"{_fmt(tx.get('converted_amount'))} {_fmt(tx.get('destination_currency'))}"),
        ("Descrição", _fmt(tx.get("description"))),
        ("Chave de idempotência", tx["idempotency_key"]),
    ]
    y = h - 66 * mm
    for label, value in rows:
        c.setFillColor(colors.HexColor("#6c757d"))
        c.setFont("Helvetica", 9)
        c.drawString(20 * mm, y, label.upper())
        c.setFillColor(colors.black)
        c.setFont("Helvetica-Bold", 11)
        c.drawString(75 * mm, y, str(value)[:70])
        y -= 9 * mm

    y -= 4 * mm
    c.setFont("Helvetica-Bold", 10)
    c.drawString(20 * mm, y, "Integridade (SHA-256 da mensagem canónica da transacção):")
    c.setFont("Courier", 9)
    c.drawString(20 * mm, y - 6 * mm, _fmt(tx.get("integrity_hash")))
    y -= 18 * mm
    c.setFont("Helvetica-Bold", 10)
    c.drawString(20 * mm, y, "Participantes 2PC:")
    c.setFont("Helvetica", 9)
    for p in tx.get("participants", []):
        y -= 6 * mm
        c.drawString(22 * mm, y, f"{p['role']:<7} {p['node']:<15} {p['account_number']}  "
                                 f"{p['amount']} {p['currency']}  -> {p['state']}")
    c.setFont("Helvetica-Oblique", 8)
    c.setFillColor(colors.HexColor("#6c757d"))
    c.drawString(20 * mm, 15 * mm, "Documento gerado pelo Nó 1 (Coordenador). Protótipo académico ISUTC — "
                                   "Sistemas Distribuídos e Paralelos.")
    c.showPage()
    c.save()
    pdf = buf.getvalue()
    # Arquivo no NFS em segundo plano: o download nunca espera pelo sistema de ficheiros remoto
    path = gsb_nfs.write_file_async("receipts", f"comprovativo-{tx['id']}.pdf", pdf)
    return pdf, path


OP_TITLE = {"DEPOSIT": "Comprovativo de Depósito", "WITHDRAWAL": "Comprovativo de Levantamento"}
CHANNEL_PT = {"CASH": "Numerário (balcão/ATM)", "MPESA": "M-Pesa (simulado)", "EMOLA": "e-Mola (simulado)"}


def build_operation_receipt(op: dict) -> tuple[bytes, str | None]:
    """Comprovativo de depósito/levantamento (op já serializado com out())."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    w, h = A4
    c.setFillColor(colors.HexColor("#0b2545"))
    c.rect(0, h - 38 * mm, w, 38 * mm, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 20)
    c.drawString(20 * mm, h - 20 * mm, "Global-Scale Bank")
    c.setFont("Helvetica", 11)
    c.drawString(20 * mm, h - 28 * mm, OP_TITLE[op["type"]])
    ok = op["status"] == "COMPLETED"
    c.setFillColor(colors.HexColor("#198754") if ok else colors.HexColor("#dc3545"))
    c.setFont("Helvetica-Bold", 14)
    c.drawString(20 * mm, h - 52 * mm, "OPERAÇÃO CONCLUÍDA" if ok else f"ESTADO: {op['status']}")
    rows = [
        ("ID da operação", op["id"]),
        ("Data", _fmt(op["created_at"])[:19].replace("T", " ") + " UTC"),
        ("Conta", op["account_number"]),
        ("Canal", CHANNEL_PT[op["channel"]] + (f"  {op['phone_masked']}" if op.get("phone_masked") else "")),
        ("Montante na conta", f"{op['amount']} {op['currency']}"),
    ]
    if op.get("external_amount"):
        rows += [("Montante na carteira", f"{op['external_amount']} {op['external_currency']}"),
                 ("Taxa de câmbio", f"{op['exchange_rate']}  (VALOR DE DEMONSTRAÇÃO)")]
    if op.get("provider_reference"):
        rows.append(("Referência do operador", f"{op['provider_reference']}  (simulada)"))
    if op.get("withdrawal_code"):
        rows.append(("Código de levantamento", op["withdrawal_code"]))
    rows += [("Saldo após a operação", f"{_fmt(op.get('balance_after'))} {op['currency']}"),
             ("Chave de idempotência", op["idempotency_key"])]
    y = h - 66 * mm
    for label, value in rows:
        c.setFillColor(colors.HexColor("#6c757d"))
        c.setFont("Helvetica", 9)
        c.drawString(20 * mm, y, label.upper())
        c.setFillColor(colors.black)
        c.setFont("Helvetica-Bold", 11)
        c.drawString(75 * mm, y, str(value)[:70])
        y -= 9 * mm
    y -= 4 * mm
    c.setFont("Helvetica-Bold", 10)
    c.drawString(20 * mm, y, "Integridade (SHA-256 da mensagem canónica da operação):")
    c.setFont("Courier", 9)
    c.drawString(20 * mm, y - 6 * mm, _fmt(op.get("integrity_hash")))
    c.setFont("Helvetica-Oblique", 8)
    c.setFillColor(colors.HexColor("#6c757d"))
    c.drawString(20 * mm, 20 * mm, "M-Pesa e e-Mola são SIMULADOS neste protótipo (sem ligação aos operadores reais).")
    c.drawString(20 * mm, 15 * mm, "Documento gerado pelo Nó 1. Protótipo académico ISUTC — Sistemas Distribuídos e Paralelos.")
    c.showPage()
    c.save()
    pdf = buf.getvalue()
    path = gsb_nfs.write_file_async("receipts", f"comprovativo-operacao-{op['id']}.pdf", pdf)
    return pdf, path
