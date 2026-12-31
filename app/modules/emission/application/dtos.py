"""Emission module — output DTOs."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel

from app.modules.emission.domain.entities import ElectronicDocument
from app.modules.emission.domain.enums import EmissionStatus, Environment
from app.modules.invoicing.domain.enums import ClientDocType, DocumentType


class EmissionLineDTO(BaseModel):
    description: str
    quantity: Decimal
    unit_price: Decimal
    total: Decimal
    product_id: UUID | None = None


class ElectronicDocumentDTO(BaseModel):
    id: UUID
    environment: Environment
    document_type: DocumentType
    number: str
    client_doc_type: ClientDocType
    client_doc_number: str
    client_name: str
    client_address: str
    lines: list[EmissionLineDTO]
    subtotal: Decimal
    igv: Decimal
    total: Decimal
    issued_at: datetime
    status: EmissionStatus
    sunat_code: str
    sunat_message: str
    #: Opens the PDF without an account. Empty until SUNAT accepts it.
    share_token: str
    #: On a credit note, the comprobante it undoes. On that comprobante, the note that undid it.
    corrects_number: str
    cancelled_by: str
    can_cancel: bool
    payment_method: str = ""

    @classmethod
    def from_entity(cls, d: ElectronicDocument) -> ElectronicDocumentDTO:
        return cls(
            id=d.id, environment=d.environment, document_type=d.document_type, number=d.number,
            client_doc_type=d.client_doc_type, client_doc_number=d.client_doc_number,
            client_name=d.client_name, client_address=d.client_address,
            lines=[
                EmissionLineDTO(description=x.description, quantity=x.quantity, unit_price=x.unit_price, total=x.total, product_id=x.product_id)
                for x in d.lines
            ],
            subtotal=d.subtotal, igv=d.igv, total=d.total, issued_at=d.issued_at, status=d.status,
            sunat_code=d.sunat_code, sunat_message=d.sunat_message,
            share_token=d.share_token if d.status == EmissionStatus.ACEPTADO else "",
            corrects_number=d.corrects.number if d.corrects else "", cancelled_by=d.cancelled_by,
            can_cancel=d.status == EmissionStatus.ACEPTADO and not d.corrects and not d.cancelled_by,
            payment_method=d.payment_method,
        )


class EmissionSetupDTO(BaseModel):
    #: Where the next comprobante goes.
    environment: Environment
    issuer_name: str
    issuer_ruc: str
    #: Why this company cannot issue yet, or null when it can.
    problem: str | None
    #: Whether a sale can be dictated (an AI key is configured).
    dictation: bool
    #: Whether a DNI or RUC brings the customer's name (a registry token is configured).
    client_lookup: bool


class SeriesDTO(BaseModel):
    """Where a real series goes. The numbers are bria's own: SUNAT's portal uses other series."""

    series: str
    name: str
    next: int


class ActivationDTO(BaseModel):
    """State of real issuing. It never carries a secret, not even back to its owner."""

    #: Whether this server can issue for real, or why not.
    unavailable: str | None
    ruc: str
    #: The name on every real comprobante, as SUNAT has it. Empty until the owner writes it.
    legal_name: str
    shop_name: str
    #: Whether the key asked for each real comprobante was created.
    has_pin: bool
    configured: bool
    live: bool
    certificate_name: str = ""
    certificate_expires_at: datetime | None = None
    sol_user_hint: str = ""
    numbering: list[SeriesDTO] = []
    #: A number SUNAT already had. Nothing is issued until the owner checks it.
    clash: str = ""
    #: When the last automatic copy of the database was made; null when there is none.
    last_backup_at: datetime | None = None
