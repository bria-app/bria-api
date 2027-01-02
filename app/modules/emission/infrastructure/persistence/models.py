"""Emission module — ORM models."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import JSON, Boolean, Integer, LargeBinary, Numeric, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.infrastructure.database import Base, TimestampMixin, UUIDMixin
from app.shared.infrastructure.database.portable import UTCDateTime


class ElectronicDocumentModel(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "electronic_documents"
    __table_args__ = (
        UniqueConstraint("company_id", "request_id", name="uq_electronic_documents_request"),
        UniqueConstraint(
            "company_id", "environment", "series", "correlativo", name="uq_electronic_documents_number"
        ),
    )

    company_id: Mapped[UUID] = mapped_column(index=True, nullable=False)
    request_id: Mapped[UUID] = mapped_column(nullable=False)
    environment: Mapped[str] = mapped_column(String(10), nullable=False)
    document_type: Mapped[str] = mapped_column(String(10), nullable=False)
    series: Mapped[str] = mapped_column(String(4), nullable=False)
    correlativo: Mapped[int] = mapped_column(Integer, nullable=False)
    issuer_ruc: Mapped[str] = mapped_column(String(11), nullable=False)
    issuer_name: Mapped[str] = mapped_column(String(255), nullable=False)
    issuer_trade_name: Mapped[str] = mapped_column(String(255), nullable=False, default="", server_default="")
    issuer_address: Mapped[str] = mapped_column(String(255), nullable=False)
    client_doc_type: Mapped[str] = mapped_column(String(10), nullable=False)
    client_doc_number: Mapped[str] = mapped_column(String(11), nullable=False)
    client_name: Mapped[str] = mapped_column(String(255), nullable=False)
    client_address: Mapped[str] = mapped_column(String(255), nullable=False)
    lines: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)
    subtotal: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    igv: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    total: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    issued_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    share_token: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    sunat_code: Mapped[str] = mapped_column(String(10), nullable=False)
    sunat_message: Mapped[str] = mapped_column(String(1000), nullable=False)
    xml: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    xml_hash: Mapped[str] = mapped_column(String(100), nullable=False)
    cdr: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    #: Only on a credit note: the comprobante it undoes.
    corrects_id: Mapped[UUID | None] = mapped_column(index=True, nullable=True)
    corrects_number: Mapped[str | None] = mapped_column(String(15), nullable=True)
    corrects_reason: Mapped[str | None] = mapped_column(String(2), nullable=True)
    payment_method: Mapped[str] = mapped_column(String(15), nullable=False, default="", server_default="")
    #: The sale of the till it is of (`SaleInfo`); null when it comes from «Emitir».
    sale: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class EmissionCounterModel(Base, UUIDMixin, TimestampMixin):
    """The highest number each series has reached. It only goes up, even if comprobantes are missing."""

    __tablename__ = "emission_counters"
    __table_args__ = (UniqueConstraint("company_id", "environment", "series", name="uq_emission_counters_series"),)

    company_id: Mapped[UUID] = mapped_column(nullable=False)
    environment: Mapped[str] = mapped_column(String(10), nullable=False)
    series: Mapped[str] = mapped_column(String(4), nullable=False)
    last: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    #: Up to where the owner checked the series in SUNAT.
    confirmed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class EmissionCredentialsModel(Base, UUIDMixin, TimestampMixin):
    """What a company needs to issue for real. `sealed` is ciphered: see `vault`."""

    __tablename__ = "emission_credentials"

    company_id: Mapped[UUID] = mapped_column(unique=True, nullable=False)
    sealed: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    certificate_name: Mapped[str] = mapped_column(String(200), nullable=False)
    certificate_expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    sol_user_hint: Mapped[str] = mapped_column(String(20), nullable=False)
    live: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
