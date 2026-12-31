"""Closing module — ORM model."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import Date, Numeric, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.infrastructure.database import Base, TimestampMixin, UUIDMixin
from app.shared.infrastructure.database.portable import UTCDateTime


class DayClosingModel(Base, UUIDMixin, TimestampMixin):
    """One per shop and day; closing again replaces it."""

    __tablename__ = "day_closings"
    __table_args__ = (UniqueConstraint("company_id", "day", name="uq_day_closings_day"),)

    company_id: Mapped[UUID] = mapped_column(nullable=False)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    opening: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    withdrawn: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    counted: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    cash_sales: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    note: Mapped[str] = mapped_column(String(250), nullable=False)
    closed_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
