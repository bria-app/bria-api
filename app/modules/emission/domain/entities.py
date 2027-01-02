"""Emission module domain — an electronic comprobante sent to SUNAT.

Its lines are free text. One may also say which product of the inventory it is; only those, and only
when issued for real, become sales and take units out of stock. Prices include IGV (18 %).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from app.modules.emission.domain.enums import CancelReason, EmissionStatus, Environment
from app.modules.invoicing.domain.enums import ClientDocType, DocumentType
from app.modules.invoicing.domain.services import split_igv_inclusive

CENT = Decimal("0.01")

#: Apart from the till's B001/F001 and from SUNAT's portal (EB01/E001), so no numbering affects
#: another. The last value tells whether it is a credit note.
SERIES: dict[tuple[Environment, DocumentType, bool], str] = {
    (Environment.BETA, DocumentType.BOLETA, False): "BP01",
    (Environment.BETA, DocumentType.FACTURA, False): "FP01",
    (Environment.BETA, DocumentType.BOLETA, True): "BPN1",
    (Environment.BETA, DocumentType.FACTURA, True): "FPN1",
    (Environment.PRODUCTION, DocumentType.BOLETA, False): "BR01",
    (Environment.PRODUCTION, DocumentType.FACTURA, False): "FR01",
    (Environment.PRODUCTION, DocumentType.BOLETA, True): "BC01",
    (Environment.PRODUCTION, DocumentType.FACTURA, True): "FC01",
}
#: SUNAT's «already registered»: that number is taken, by this comprobante or by a lost one.
ALREADY_REGISTERED = "1033"
CREDIT_NOTE_CODE = "07"
CANCEL_REASON = {
    CancelReason.CANCELLED: "Anulación de la operación", CancelReason.RETURNED: "Devolución total",
}

#: SUNAT catalog 01.
DOCUMENT_CODE = {DocumentType.FACTURA: "01", DocumentType.BOLETA: "03"}
#: SUNAT catalog 06 («0» = no document).
CLIENT_DOC_CODE = {ClientDocType.RUC: "6", ClientDocType.DNI: "1", ClientDocType.NONE: "0"}


@dataclass(frozen=True)
class EmissionLine:
    description: str
    quantity: Decimal
    unit_price: Decimal  # IGV included
    product_id: UUID | None = None
    #: Off the whole line, IGV included.
    discount: Decimal = Decimal("0")

    @property
    def gross(self) -> Decimal:
        return (self.quantity * self.unit_price).quantize(CENT, rounding=ROUND_HALF_UP)

    @property
    def total(self) -> Decimal:
        return self.gross - self.discount

    @property
    def base(self) -> Decimal:
        return split_igv_inclusive(self.total)[0]

    @property
    def igv(self) -> Decimal:
        return self.total - self.base


def totals(lines: list[EmissionLine]) -> tuple[Decimal, Decimal, Decimal]:
    """(op. gravada, igv, total). Adds up the rounded lines, as SUNAT checks the header."""
    base = sum((line.base for line in lines), Decimal("0.00"))
    total = sum((line.total for line in lines), Decimal("0.00"))
    return base, total - base, total


@dataclass(frozen=True)
class Issuer:
    """The company's data at the moment of issuing; later edits never change old comprobantes."""

    ruc: str
    #: The one registered in SUNAT for that RUC; until it is written, the shop's.
    name: str
    address: str
    #: What customers know the shop by, when it is another one.
    trade_name: str = ""


@dataclass(frozen=True)
class Correction:
    """What a credit note undoes. `document_type` of the note is the one of that comprobante."""

    document_id: UUID
    number: str
    reason: CancelReason


@dataclass(frozen=True)
class SaleInfo:
    """The sale of the till this comprobante is of, as printed. SUNAT does not get it."""

    order_id: UUID
    seller: str = ""
    phone: str = ""
    #: (how, how much), as she was paid.
    payments: tuple[tuple[str, Decimal], ...] = ()
    received: Decimal | None = None
    change: Decimal | None = None


@dataclass
class ElectronicDocument:
    id: UUID
    company_id: UUID
    request_id: UUID
    environment: Environment
    document_type: DocumentType
    series: str
    correlativo: int
    issuer: Issuer
    client_doc_type: ClientDocType
    client_doc_number: str
    client_name: str
    client_address: str
    lines: list[EmissionLine]
    subtotal: Decimal
    igv: Decimal
    total: Decimal
    issued_at: datetime
    #: Long random secret: whoever has it can open the PDF, and nothing else, without an account.
    share_token: str
    status: EmissionStatus = EmissionStatus.PENDIENTE
    sunat_code: str = ""
    sunat_message: str = ""
    xml: bytes = b""
    xml_hash: str = ""
    cdr: bytes | None = None
    #: Set only on a credit note.
    corrects: Correction | None = None
    #: Number of the credit note that undid this one (accepted, or on its way), or empty.
    cancelled_by: str = ""
    #: How she was paid, for closing the day. Empty: nobody said. It is not part of the comprobante.
    payment_method: str = ""
    #: None when it comes from «Emitir»: then the comprobante itself is the sale.
    sale: SaleInfo | None = None

    @property
    def number(self) -> str:
        return f"{self.series}-{self.correlativo}"

    @property
    def code(self) -> str:
        return CREDIT_NOTE_CODE if self.corrects else DOCUMENT_CODE[self.document_type]

    @property
    def file_name(self) -> str:
        """SUNAT's mandatory file name, without extension."""
        return f"{self.issuer.ruc}-{self.code}-{self.number}"
