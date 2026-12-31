"""Printed representation of a comprobante: an 80 mm ticket that reads well on a phone."""
from __future__ import annotations

import io
from decimal import Decimal

from reportlab.graphics import renderPDF
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing
from reportlab.lib.units import mm
from reportlab.lib.utils import simpleSplit
from reportlab.pdfgen.canvas import Canvas

from app.modules.emission.domain.entities import CANCEL_REASON, CLIENT_DOC_CODE, ElectronicDocument
from app.modules.emission.domain.enums import EmissionStatus, Environment
from app.modules.emission.domain.words import amount_in_words
from app.modules.emission.infrastructure.sunat.ubl import LIMA
from app.modules.invoicing.domain.enums import DocumentType

WIDTH, MARGIN, QR = 80 * mm, 5 * mm, 32 * mm
REGULAR, BOLD = "Helvetica", "Helvetica-Bold"
TITLE = {DocumentType.BOLETA: "BOLETA DE VENTA ELECTRÓNICA", DocumentType.FACTURA: "FACTURA ELECTRÓNICA"}


def _title(d: ElectronicDocument) -> str:
    return "NOTA DE CRÉDITO ELECTRÓNICA" if d.corrects else TITLE[d.document_type]


def quantity(value: Decimal) -> str:
    return f"{value:f}".rstrip("0").rstrip(".") if "." in f"{value:f}" else f"{value:f}"


def _money(value: Decimal) -> str:
    return f"{value:,.2f}"


class _Ticket:
    """Draws downwards. A first pass with no canvas measures how tall the page must be."""

    def __init__(self, canvas: Canvas | None, height: float) -> None:
        self.canvas, self.y = canvas, height - MARGIN

    def text(self, value: str, size: float = 8, font: str = REGULAR, center: bool = False) -> None:
        for row in simpleSplit(value, font, size, WIDTH - 2 * MARGIN):
            self.y -= size * 1.3
            if self.canvas:
                self.canvas.setFont(font, size)
                if center:
                    self.canvas.drawCentredString(WIDTH / 2, self.y, row)
                else:
                    self.canvas.drawString(MARGIN, self.y, row)

    def pair(self, left: str, right: str, size: float = 8, font: str = REGULAR) -> None:
        self.y -= size * 1.3
        if self.canvas:
            self.canvas.setFont(font, size)
            self.canvas.drawString(MARGIN, self.y, left)
            self.canvas.drawRightString(WIDTH - MARGIN, self.y, right)

    def rule(self) -> None:
        self.y -= 5
        if self.canvas:
            self.canvas.setDash(2, 2)
            self.canvas.line(MARGIN, self.y, WIDTH - MARGIN, self.y)
        self.y -= 2

    def qr(self, value: str) -> None:
        self.y -= QR + 4
        if self.canvas:
            widget = QrCodeWidget(value, barLevel="Q")
            x0, y0, x1, y1 = widget.getBounds()
            drawing = Drawing(QR, QR, transform=[QR / (x1 - x0), 0, 0, QR / (y1 - y0), 0, 0])
            drawing.add(widget)
            renderPDF.draw(drawing, self.canvas, (WIDTH - QR) / 2, self.y)


def _draw(t: _Ticket, d: ElectronicDocument) -> None:
    issued = d.issued_at.astimezone(LIMA)
    test = d.environment == Environment.BETA
    if test:
        t.text("*** PRUEBA - SIN VALOR ***", 11, BOLD, center=True)
        t.rule()
    t.text(d.issuer.trade_name or d.issuer.name, 11, BOLD, center=True)
    if d.issuer.trade_name:
        t.text(d.issuer.name, 9, center=True)
    t.text(f"RUC {d.issuer.ruc}", 9, center=True)
    if d.issuer.address:
        t.text(d.issuer.address, center=True)
    t.rule()
    t.text(_title(d), 9.5, BOLD, center=True)
    t.text(d.number, 11, BOLD, center=True)
    t.rule()
    t.text(f"Fecha: {issued:%d/%m/%Y %H:%M}")
    t.text(f"Cliente: {d.client_name or 'Clientes varios'}")
    if d.client_doc_number:
        t.text(f"{d.client_doc_type.value.upper()}: {d.client_doc_number}")
    if d.client_address:
        t.text(f"Dirección: {d.client_address}")
    if d.corrects:
        t.text(f"Modifica a: {d.corrects.number}")
        t.text(f"Motivo: {CANCEL_REASON[d.corrects.reason]}")
    elif d.document_type == DocumentType.FACTURA:
        t.text("Forma de pago: Contado")
    t.rule()
    for line in d.lines:
        t.text(line.description, 8.5, BOLD)
        t.pair(f"{quantity(line.quantity)} x S/ {_money(line.unit_price)}", f"S/ {_money(line.total)}", 8.5)
    t.rule()
    t.pair("Op. gravada", f"S/ {_money(d.subtotal)}")
    t.pair("IGV 18 %", f"S/ {_money(d.igv)}")
    t.pair("TOTAL", f"S/ {_money(d.total)}", 12, BOLD)
    t.text(f"SON: {amount_in_words(d.total)}", 7)
    # RUC | tipo | serie | número | IGV | total | fecha | tipo doc. cliente | núm. doc. | resumen
    t.qr("|".join([
        d.issuer.ruc, d.code, d.series, str(d.correlativo), str(d.igv), str(d.total),
        f"{issued:%Y-%m-%d}", CLIENT_DOC_CODE[d.client_doc_type], d.client_doc_number or "-", d.xml_hash,
    ]))
    t.text(f"Resumen: {d.xml_hash}", 6, center=True)
    t.text(f"Representación impresa de la {_title(d).lower()}.", 7, center=True)
    if d.cancelled_by:
        t.text(f"ANULADA CON LA NOTA DE CRÉDITO {d.cancelled_by}", 9, BOLD, center=True)
    if d.status == EmissionStatus.PENDIENTE:
        t.text("Pendiente de envío a SUNAT.", 8, BOLD, center=True)
    elif d.status == EmissionStatus.RECHAZADO:
        t.text("RECHAZADA POR SUNAT - NO VÁLIDA", 9, BOLD, center=True)
    if test:
        t.text("Emitida en el ambiente de pruebas de SUNAT. No es un comprobante de pago.", 8, BOLD, center=True)


def render_pdf(d: ElectronicDocument) -> bytes:
    probe = _Ticket(None, 0)
    _draw(probe, d)
    height = -probe.y + MARGIN
    out = io.BytesIO()
    canvas = Canvas(out, pagesize=(WIDTH, height))
    canvas.setTitle(f"{_title(d)} {d.number}")
    _draw(_Ticket(canvas, height), d)
    canvas.save()
    return out.getvalue()
