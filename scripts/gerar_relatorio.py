"""Gera docs/RELATORIO_TECNICO.pdf a partir da documentação Markdown, das capturas de ecrã e das
evidências reais dos testes (tests/evidencias/*.log).

Uso:   pip install reportlab==4.2.5
       python scripts/gerar_relatorio.py
"""
from __future__ import annotations

import datetime as dt
import glob
import os
import re

from reportlab.graphics.shapes import Drawing, Line, Polygon, Rect, String
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import (Image, KeepTogether, PageBreak, Paragraph, Preformatted, SimpleDocTemplate,
                                Spacer, Table, TableStyle)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCS = os.path.join(ROOT, "docs")
OUT = os.path.join(DOCS, "RELATORIO_TECNICO.pdf")
NAVY = colors.HexColor("#0b2545")
TEAL = colors.HexColor("#1d7874")

ss = getSampleStyleSheet()
S = {
    "title": ParagraphStyle("t", parent=ss["Title"], textColor=NAVY, fontSize=26, leading=32),
    "sub": ParagraphStyle("s", parent=ss["Normal"], alignment=TA_CENTER, fontSize=13, leading=18, textColor=colors.grey),
    "h1": ParagraphStyle("h1", parent=ss["Heading1"], textColor=NAVY, fontSize=17, spaceBefore=6, spaceAfter=8),
    "h2": ParagraphStyle("h2", parent=ss["Heading2"], textColor=NAVY, fontSize=13.5, spaceBefore=10, spaceAfter=5),
    "h3": ParagraphStyle("h3", parent=ss["Heading3"], textColor=TEAL, fontSize=11.5, spaceBefore=8, spaceAfter=4),
    "p": ParagraphStyle("p", parent=ss["BodyText"], fontSize=9.6, leading=13.4, spaceAfter=5),
    "li": ParagraphStyle("li", parent=ss["BodyText"], fontSize=9.6, leading=13.2, leftIndent=12, bulletIndent=2),
    "cell": ParagraphStyle("c", parent=ss["BodyText"], fontSize=7.8, leading=9.6),
    "cellh": ParagraphStyle("ch", parent=ss["BodyText"], fontSize=7.8, leading=9.6, textColor=colors.white,
                            fontName="Helvetica-Bold"),
    "code": ParagraphStyle("code", parent=ss["Code"], fontSize=7.2, leading=8.8, backColor=colors.HexColor("#f3f5f9"),
                           borderPadding=4, leftIndent=4),
    "cap": ParagraphStyle("cap", parent=ss["Italic"], fontSize=8.5, alignment=TA_CENTER, textColor=colors.grey,
                          spaceAfter=10),
}


def inline(text: str) -> str:
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<i>\1</i>", text)
    text = re.sub(r"`([^`]+)`", r"<font face='Courier' size='8.4'>\1</font>", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    return text


def table(rows: list[list[str]]) -> Table:
    data = [[Paragraph(inline(c), S["cellh"] if i == 0 else S["cell"]) for c in r] for i, r in enumerate(rows)]
    ncol = max(len(r) for r in rows)
    data = [r + [""] * (ncol - len(r)) for r in data]
    t = Table(data, repeatRows=1, colWidths=[17 * cm / ncol] * ncol)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), NAVY), ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#c8d0dc")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f6f8fb")]),
        ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]))
    return t


def markdown(path: str, skip_title: bool = True, shift: int = 0) -> list:
    """Conversor Markdown simples (títulos, parágrafos, listas, tabelas, código). Diagramas Mermaid
    são omitidos (o relatório tem o seu próprio diagrama desenhado)."""
    lines = open(path, encoding="utf-8").read().splitlines()
    flow, para, tbl, i = [], [], [], 0

    def flush():
        nonlocal para, tbl
        if para:
            flow.append(Paragraph(inline(" ".join(para)), S["p"]))
            para = []
        if tbl:
            rows = [[c.strip() for c in r.strip().strip("|").split("|")] for r in tbl
                    if not re.match(r"^\s*\|?\s*:?-{2,}", r)]
            flow.append(table(rows))
            flow.append(Spacer(1, 6))
            tbl = []

    while i < len(lines):
        line = lines[i]
        if line.startswith("```"):
            flush()
            lang = line[3:].strip()
            block = []
            i += 1
            while i < len(lines) and not lines[i].startswith("```"):
                block.append(lines[i])
                i += 1
            if lang != "mermaid":
                flow.append(Preformatted("\n".join(block), S["code"]))
                flow.append(Spacer(1, 5))
            elif block and block[0].strip() == "sequenceDiagram":
                # diagrama de sequência -> lista numerada das mensagens
                names = dict(re.findall(r"participant (\S+) as (.+)", "\n".join(block)))
                steps = [["#", "De", "Para", "Mensagem"]]
                k = 0
                for b in block:
                    m = re.match(r"\s*(\w+)-?->>(\w+):\s*(.+)", b)
                    n = re.match(r"\s*Note over .*?:\s*(.+)", b)
                    if m:
                        k += 1
                        steps.append([str(k), names.get(m[1], m[1]), names.get(m[2], m[2]), m[3]])
                    elif n:
                        steps.append(["", "", "", f"**{n[1]}**"])
                flow.append(table(steps))
                flow.append(Spacer(1, 6))
        elif line.startswith("#"):
            flush()
            level = len(line) - len(line.lstrip("#"))
            text = line.lstrip("#").strip()
            if not (skip_title and level == 1):
                style = S[{1: "h1", 2: "h2"}.get(level + shift, "h3")]
                flow.append(Paragraph(inline(text), style))
        elif line.strip().startswith("|"):
            if para:
                flush()
            tbl.append(line)
        elif re.match(r"^\s*([*-]|\d+\.)\s+", line):
            flush()
            text = re.sub(r"^\s*([*-]|\d+\.)\s+", "", line)
            while i + 1 < len(lines) and lines[i + 1].startswith("  ") and lines[i + 1].strip() \
                    and not re.match(r"^\s*([*-]|\d+\.)\s+", lines[i + 1]) and not lines[i + 1].strip().startswith("```"):
                i += 1
                text += " " + lines[i].strip()
            flow.append(Paragraph(inline(text), S["li"], bulletText="•"))
        elif not line.strip() or line.strip() == "---":
            flush()
        else:
            if tbl:
                flush()
            para.append(line.strip())
        i += 1
    flush()
    return flow


def architecture_drawing() -> Drawing:
    d = Drawing(17 * cm, 10.5 * cm)

    def box(x, y, w, h, title, sub, fill):
        d.add(Rect(x, y, w, h, rx=6, ry=6, fillColor=fill, strokeColor=NAVY, strokeWidth=0.8))
        d.add(String(x + w / 2, y + h - 13, title, textAnchor="middle", fontName="Helvetica-Bold", fontSize=8.5,
                     fillColor=NAVY))
        for k, s in enumerate(sub):
            d.add(String(x + w / 2, y + h - 25 - k * 10, s, textAnchor="middle", fontName="Helvetica", fontSize=7))

    def arrow(x1, y1, x2, y2, label=""):
        d.add(Line(x1, y1, x2, y2, strokeColor=TEAL, strokeWidth=1.2))
        import math
        a = math.atan2(y2 - y1, x2 - x1)
        p = [x2, y2, x2 - 7 * math.cos(a - 0.4), y2 - 7 * math.sin(a - 0.4), x2 - 7 * math.cos(a + 0.4),
             y2 - 7 * math.sin(a + 0.4)]
        d.add(Polygon(p, fillColor=TEAL, strokeColor=TEAL))
        if label:
            d.add(String((x1 + x2) / 2 + 3, (y1 + y2) / 2 + 3, label, fontName="Helvetica-Oblique", fontSize=6.5,
                         fillColor=colors.HexColor("#444444")))

    light = colors.HexColor("#e8eef7")
    green = colors.HexColor("#e3f2ef")
    d.add(Rect(2, 2, 17 * cm - 4, 8.2 * cm, fillColor=None, strokeColor=colors.grey, strokeDashArray=[3, 3]))
    d.add(String(10, 8.2 * cm - 10, "rede privada gsb-net 172.28.0.0/24", fontName="Helvetica-Oblique", fontSize=7,
                 fillColor=colors.grey))
    box(180, 255, 120, 34, "Browser / Postman", ["https://localhost:8443"], colors.white)
    box(165, 150, 150, 70, "NÓ 1 — node1-central", ["172.28.0.10 · FastAPI", "Gateway · Auth JWT RS256",
                                                    "Coordenador 2PC · Admin"], light)
    box(330, 165, 105, 40, "node1-db", ["PostgreSQL · TLS"], green)
    box(30, 165, 110, 40, "nfs-server", ["NFSv4.2 · 172.28.0.12"], green)
    box(25, 40, 150, 62, "NÓ 2 — node2-europe", ["172.28.0.20 · FastAPI", "contas EUR · participante"], light)
    box(305, 40, 150, 62, "NÓ 3 — node3-america", ["172.28.0.30 · FastAPI", "contas USD · participante"], light)
    box(30, 8, 140, 24, "node2-db (PostgreSQL)", [], green)
    box(310, 8, 140, 24, "node3-db (PostgreSQL)", [], green)
    box(190, 60, 100, 40, "legacy-java", ["Java 21 · XML"], colors.HexColor("#fff4dc"))
    arrow(240, 255, 240, 222, "HTTPS")
    arrow(315, 185, 330, 185)
    arrow(200, 150, 120, 104, "HTTPS+JWT")
    arrow(280, 150, 360, 104, "HTTPS+JWT")
    arrow(240, 150, 240, 102, "XML")
    arrow(165, 185, 142, 185)
    arrow(85, 165, 85, 104, "mount")
    arrow(100, 40, 100, 33)
    arrow(380, 40, 380, 33)
    return d


def test_summary() -> list:
    rows = [["Suite", "Resultado", "Executada em"]]
    for log in sorted(glob.glob(os.path.join(ROOT, "tests", "evidencias", "*.log"))):
        text = open(log, encoding="utf-8").read()
        m = re.search(r"== (\S+): (\d+)/(\d+) verificações passaram", text)
        when = re.search(r"executado em (.+)", text)
        if m:
            rows.append([m.group(1), f"{m.group(2)}/{m.group(3)} verificações", when.group(1) if when else ""])
    return [table(rows)] if len(rows) > 1 else [Paragraph("Sem evidências — execute python tests/run_all.py", S["p"])]


def screenshot(name: str, caption: str, width=16 * cm) -> list:
    path = os.path.join(DOCS, "imagens", name)
    if not os.path.exists(path):
        return []
    img = Image(path)
    ratio = img.imageHeight / img.imageWidth
    h = min(width * ratio, 21 * cm)
    img.drawWidth, img.drawHeight = h / ratio, h
    return [KeepTogether([img, Paragraph(caption, S["cap"])])]


def on_page(canvas, doc):
    canvas.saveState()
    canvas.setFont("Helvetica", 7.5)
    canvas.setFillColor(colors.grey)
    canvas.drawString(2 * cm, 1.2 * cm, "Global-Scale Bank — Relatório Técnico · ISUTC · Sistemas Distribuídos e Paralelos")
    canvas.drawRightString(19 * cm, 1.2 * cm, f"{doc.page}")
    canvas.restoreState()


def build() -> None:
    story = [Spacer(1, 4 * cm), Paragraph("Global-Scale Bank", S["title"]),
             Paragraph("Plataforma bancária digital distribuída — Relatório Técnico", S["sub"]), Spacer(1, 0.6 * cm),
             Paragraph("Instituto Superior de Transportes e Comunicações (ISUTC)<br/>"
                       "Sistemas Distribuídos e Paralelos — Exame prático laboratorial", S["sub"]),
             Spacer(1, 1.2 * cm), architecture_drawing(), Spacer(1, 1 * cm),
             Paragraph(f"Gerado em {dt.date.today().strftime('%d/%m/%Y')}", S["sub"]), PageBreak()]

    story += [Paragraph("1. Introdução", S["h1"]), Paragraph(
        "O Global-Scale Bank é um protótipo académico de um banco digital distribuído por três nós: um servidor "
        "central/coordenador e dois servidores regionais (Europa e América), cada um com a sua base de dados "
        "PostgreSQL. O objectivo é demonstrar, com funcionalidades bancárias reais mas essenciais, os conceitos de "
        "arquitectura distribuída, transacções distribuídas (Two-Phase Commit), segurança (TLS, JWT, SHA-256), "
        "bases de dados fragmentadas, sistemas de ficheiros distribuídos (NFS), interoperabilidade (Python e Java) "
        "e tolerância a falhas. Todas as funcionalidades descritas foram implementadas e verificadas por testes "
        "automáticos cujos resultados constam da secção de evidências.", S["p"]),
        Paragraph("Tecnologias: Python 3.12 + FastAPI, PostgreSQL 16, Java 21, Docker e Docker Compose, NFSv4.2, "
                  "HTML/CSS/JavaScript + Bootstrap 5, PyJWT (RS256), OpenSSL, Postman/newman.", S["p"])]

    sections = [("2. Arquitectura, protocolo 2PC, segurança e NFS", "ARQUITECTURA.md"),
                ("3. Bases de dados distribuídas", "BASE_DE_DADOS.md"),
                ("4. Serviços Web — API REST", "API.md")]
    for title, md in sections:
        story += [PageBreak(), Paragraph(title, S["h1"])] + markdown(os.path.join(DOCS, md))

    story += [PageBreak(), Paragraph("5. Interface do sistema", S["h1"]),
              Paragraph("Os painéis consomem exclusivamente as APIs; nenhum saldo é calculado no browser.", S["p"])]
    for name, cap in (("00_login.png", "Figura 1 — Autenticação e registo"),
                      ("cliente_dashboard.png", "Figura 2 — Dashboard do cliente (dados do Nó 2)"),
                      ("cliente_transferencia_resultado.png", "Figura 3 — Resultado de uma transferência 2PC Europa → América"),
                      ("cliente_deposito_confirmar.png", "Figura 4 — Depósito via M-Pesa (simulado): confirmação"),
                      ("cliente_depositar_levantar.png", "Figura 5 — Depósitos e levantamentos: numerário, M-Pesa e e-Mola (Saga)"),
                      ("admin_dashboard.png", "Figura 6 — Dashboard do administrador"),
                      ("admin_operations.png", "Figura 7 — Administração: depósitos e levantamentos de todos os clientes"),
                      ("admin_nodes.png", "Figura 8 — Monitorização dos nós e bases de dados (TLS 1.3)"),
                      ("admin_audit.png", "Figura 9 — Auditoria com hash SHA-256 encadeado"),
                      ("admin_nfs.png", "Figura 10 — Armazenamento partilhado NFS"),
                      ("cliente_ib_cotacao.png", "Figura 11 — Transferência para o banco parceiro: cotação com verificação do titular"),
                      ("cliente_outros_bancos.png", "Figura 12 — Transferência interbancária concluída (TRY → débito → CONFIRM)"),
                      ("admin_partner.png", "Figura 13 — Rede interbancária: contas do parceiro, outbox, reconciliação e journal")):
        story += screenshot(name, cap)

    story += [PageBreak(), Paragraph("6. Testes e evidências", S["h1"]),
              Paragraph("Resultados da última execução de <font face='Courier'>python tests/run_all.py</font> sobre bases "
                        "de dados acabadas de criar:", S["p"])] + test_summary()
    story += markdown(os.path.join(DOCS, "EVIDENCIAS.md"), shift=1)

    story += [PageBreak(), Paragraph("7. Conteúdos teóricos aplicados", S["h1"])] + markdown(os.path.join(DOCS, "TEORIA.md"))
    story += [PageBreak(), Paragraph("8. Guia de implementação por fases", S["h1"])] + markdown(os.path.join(DOCS, "FASES.md"))
    story += [PageBreak(), Paragraph("9. Roteiro da demonstração", S["h1"])] + markdown(os.path.join(DOCS, "ROTEIRO_DEMONSTRACAO.md"))
    story += [PageBreak(), Paragraph("10. Conclusão", S["h1"]), Paragraph(
        "O protótipo cumpre os requisitos do enunciado com componentes efectivamente distribuídos: três nós que só "
        "comunicam por HTTPS, três instâncias PostgreSQL com TLS obrigatório, transferências atómicas entre regiões "
        "com Two-Phase Commit e recuperação automática, autenticação JWT emitida centralmente e validada de forma "
        "independente, integridade SHA-256, NFS real partilhado e interoperabilidade Python/Java. As limitações "
        "(coordenador único, ausência de replicação, execução numa só máquina) estão identificadas na secção 2 e "
        "não foram apresentadas como funcionalidades implementadas.", S["p"])]

    doc = SimpleDocTemplate(OUT, pagesize=A4, leftMargin=2 * cm, rightMargin=2 * cm, topMargin=1.8 * cm,
                            bottomMargin=1.8 * cm, title="Global-Scale Bank — Relatório Técnico",
                            author="Global-Scale Bank (ISUTC)")
    doc.build(story, onFirstPage=lambda c, d: None, onLaterPages=on_page)
    print(f"Relatório gerado: {OUT}")


if __name__ == "__main__":
    build()
