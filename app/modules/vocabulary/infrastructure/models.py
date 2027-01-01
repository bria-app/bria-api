"""Vocabulary module — ORM model."""
from __future__ import annotations

from uuid import UUID

from sqlalchemy import String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.infrastructure.database import Base, TimestampMixin, UUIDMixin


class ShopWordModel(Base, UUIDMixin, TimestampMixin):
    """A brand the owner wrote, or what one of her words means («peers» is «Pieers»)."""

    __tablename__ = "shop_words"
    __table_args__ = (UniqueConstraint("company_id", "heard", name="uq_shop_words_heard"),)

    company_id: Mapped[UUID] = mapped_column(nullable=False)
    #: In plain letters. The word itself when nothing different was heard.
    heard: Mapped[str] = mapped_column(String(80), nullable=False)
    meant: Mapped[str] = mapped_column(String(80), nullable=False)
