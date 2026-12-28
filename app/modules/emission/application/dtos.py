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

    @classmethod
    def from_entity(cls, d: ElectronicDocument) -> ElectronicDocumentDTO:
        return cls(
            id=d.id, environment=d.environment, document_type=d.document_type, number=d.number,
            client_doc_type=d.client_doc_type, client_doc_number=d.client_doc_number,
            client_name=d.client_name, client_address=d.client_address,
            lines=[
                EmissionLineDTO(description=x.description, quantity=x.quantity, unit_price=x.unit_price, total=x.total)
                for x in d.lines
            ],
            subtotal=d.subtotal, igv=d.igv, total=d.total, issued_at=d.issued_at, status=d.status,
            sunat_code=d.sunat_code, sunat_message=d.sunat_message,
            share_token=d.share_token if d.status == EmissionStatus.ACEPTADO else "",
        )


class EmissionSetupDTO(BaseModel):
    environment: Environment
    issuer_name: str
    issuer_ruc: str
    #: Why this company cannot issue yet, or null when it can.
    problem: str | None
    #: Whether a sale can be dictated (an AI key is configured).
    dictation: bool
    #: Whether a DNI or RUC brings the customer's name (a registry token is configured).
    client_lookup: bool
