"""Intake module — ORM models: what is being counted, before it touches the inventory."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import JSON, ForeignKey, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.infrastructure.database import Base, TimestampMixin, UUIDMixin
from app.shared.infrastructure.database.portable import UTCDateTime


class IntakeListModel(Base, UUIDMixin, TimestampMixin):
    """One person's list. «open» while counting, «waiting» for somebody who may save it, then «saved»."""

    __tablename__ = "intake_lists"

    company_id: Mapped[UUID] = mapped_column(index=True, nullable=False)
    user_id: Mapped[UUID] = mapped_column(nullable=False)
    status: Mapped[str] = mapped_column(String(10), default="open", nullable=False)
    supplier_id: Mapped[UUID | None] = mapped_column(ForeignKey("suppliers.id", ondelete="SET NULL"), nullable=True)
    saved_by: Mapped[UUID | None] = mapped_column(nullable=True)
    saved_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class IntakeItemModel(Base, UUIDMixin, TimestampMixin):
    """A garment and how many. The app makes the id, so sending it twice changes nothing."""

    __tablename__ = "intake_items"

    list_id: Mapped[UUID] = mapped_column(ForeignKey("intake_lists.id", ondelete="CASCADE"), index=True, nullable=False)
    company_id: Mapped[UUID] = mapped_column(nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    #: The one the shop already has; without it, saving creates a new one.
    product_id: Mapped[UUID | None] = mapped_column(ForeignKey("products.id", ondelete="SET NULL"), nullable=True)
    barcode: Mapped[str | None] = mapped_column(String(64), nullable=True)
    name: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    unit_cost: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    unit_price: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    category_id: Mapped[UUID | None] = mapped_column(ForeignKey("product_categories.id", ondelete="SET NULL"), nullable=True)
    attributes: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    #: The same garment in other sizes or colours shares it.
    group_id: Mapped[UUID | None] = mapped_column(nullable=True)
    #: The last scan counted here: a repeated request is not another garment.
    last_scan: Mapped[UUID | None] = mapped_column(nullable=True)
