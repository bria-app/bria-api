"""Emission module — products of the inventory on a comprobante.

It is always optional. A line without a product is free text: it never reads or moves the
inventory. One with a product takes its price from there and, once issued for real, its units.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel

from app.shared.domain.text_search import find_named


class ProductOption(BaseModel):
    id: UUID
    name: str
    price: str  # empty when the shop has not set one
    stock: int


@dataclass(frozen=True)
class ShopProduct:
    id: UUID
    name: str
    price: Decimal
    stock: int
    #: Everything it can be called by: name, codes, category and the shop's own fields.
    text: str = ""

    def option(self) -> ProductOption:
        return ProductOption(id=self.id, name=self.name, price=f"{self.price:.2f}" if self.price > 0 else "", stock=self.stock)


MAX_OPTIONS = 6


def options_for(said: str, catalog: Sequence[ShopProduct]) -> list[ProductOption]:
    """Which products it can be, those in stock first. More than a few would say nothing."""
    found = sorted(find_named(said, catalog), key=lambda p: (-p.stock, p.name))
    return [p.option() for p in found[:MAX_OPTIONS]]
