"""Sales module — presentation request schemas."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, Field, SecretStr

from app.modules.emission.domain.enums import Environment

from app.modules.sales.domain.enums import ClientDocType, PaymentMethod, SalesDocumentType


class CreateSaleRequest(BaseModel):
    product_id: UUID
    sale_date: date
    quantity: int
    unit_price: Decimal
    currency: str = "PEN"
    batch_id: UUID | None = None


class BulkSalesItem(BaseModel):
    product_id: UUID
    sale_date: date
    quantity: int
    unit_price: Decimal
    currency: str = "PEN"
    batch_id: UUID | None = None


class BulkSalesRequest(BaseModel):
    items: list[BulkSalesItem]


class CreateSalesBatchRequest(BaseModel):
    source_file: str
    period_start: date | None = None
    period_end: date | None = None


# --- POS -------------------------------------------------------------------------
class SalesOrderItemRequest(BaseModel):
    product_id: UUID
    quantity: int
    unit_price: Decimal
    discount: Decimal = Decimal("0")


class PaymentPart(BaseModel):
    method: PaymentMethod
    amount: Decimal = Field(gt=0, le=9_999_999, decimal_places=2)


class EmitRequest(BaseModel):
    """Asks for the boleta or factura of SUNAT with the sale."""

    #: What the screen said when she pressed. It must match, or nothing is sold nor issued.
    environment: Environment
    #: The short key, only for a real one.
    pin: SecretStr = SecretStr("")


class IssueForSaleRequest(EmitRequest):
    """Another comprobante for a sale: it had none, or SUNAT rejected it."""

    request_id: UUID
    document_type: SalesDocumentType = SalesDocumentType.BOLETA
    client_doc_type: ClientDocType = ClientDocType.NONE
    client_doc_number: str = Field(default="", max_length=11)
    client_name: str = Field(default="", max_length=250)
    client_address: str = Field(default="", max_length=250)


class CreateSalesOrderRequest(BaseModel):
    """Retail prices include IGV. Seller and date/time come from the session, not the body."""

    items: list[SalesOrderItemRequest]
    document_type: SalesDocumentType = SalesDocumentType.BOLETA
    client_doc_type: ClientDocType = ClientDocType.NONE
    client_doc_number: str = ""
    client_name: str = ""
    client_address: str = ""
    payment_method: PaymentMethod = PaymentMethod.EFECTIVO
    #: When paid in more than one way; they add up to the total and `payment_method` is ignored.
    payments: list[PaymentPart] = Field(default_factory=list, max_length=5)
    amount_received: Decimal | None = None
    notes: str = ""
    #: Made by the app once per sale.
    request_id: UUID | None = None
    #: Without it, a boleta or factura is only an internal one.
    emit: EmitRequest | None = None


class VoidSalesOrderRequest(BaseModel):
    reason: str = ""


class RecordLostSaleRequest(BaseModel):
    product_id: UUID
    requested_quantity: int
    available_quantity: int = 0
    source: str = "pos"
