"""Emission module domain — an electronic comprobante sent to SUNAT.

Its lines are free text on purpose: they are not catalog products, so issuing never reads or
moves inventory and does not create sales. Prices include IGV (18 %).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from app.modules.emission.domain.enums import EmissionStatus, Environment
from app.modules.invoicing.domain.enums import ClientDocType, DocumentType
from app.modules.invoicing.domain.services import split_igv_inclusive

CENT = Decimal("0.01")

#: Test series, apart from the till's B001/F001 so neither numbering affects the other.
SERIES: dict[tuple[Environment, DocumentType], str] = {
    (Environment.BETA, DocumentType.BOLETA): "BP01",
    (Environment.BETA, DocumentType.FACTURA): "FP01",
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

    @property
    def total(self) -> Decimal:
        return (self.quantity * self.unit_price).quantize(CENT, rounding=ROUND_HALF_UP)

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
    name: str
    address: str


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

    @property
    def number(self) -> str:
        return f"{self.series}-{self.correlativo}"

    @property
    def file_name(self) -> str:
        """SUNAT's mandatory file name, without extension."""
        return f"{self.issuer.ruc}-{DOCUMENT_CODE[self.document_type]}-{self.number}"
