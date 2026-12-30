"""Inventory module — automatic stockout detection.

For each active product, derives current stock from the movement ledger and opens a
StockoutEvent when stock has run out and there is no open event yet. Cross-module: reads
the product catalogue.
"""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from app.modules.inventory.application.dtos import StockoutDTO
from app.modules.inventory.domain.entities import StockoutEvent
from app.modules.inventory.domain.repositories import (
    InventoryMovementRepository,
    StockoutEventRepository,
)
from app.modules.products.domain.repositories import ProductRepository


class DetectStockouts:
    def __init__(
        self,
        *,
        products: ProductRepository,
        movements: InventoryMovementRepository,
        stockouts: StockoutEventRepository,
    ) -> None:
        self._products = products
        self._movements = movements
        self._stockouts = stockouts

    def execute(self, company_id: UUID) -> list[StockoutDTO]:
        open_products = {
            e.product_id for e in self._stockouts.list_open_by_company(company_id)
        }
        now = datetime.now(timezone.utc)

        opened: list[StockoutDTO] = []
        stock = self._movements.stock_by_product(company_id)
        for product in self._products.list_active(company_id):
            if product.id is None or product.id in open_products:
                continue
            if stock.get(product.id, 0) <= 0:
                event = StockoutEvent(
                    company_id=company_id,
                    product_id=product.id,
                    started_at=now,
                )
                opened.append(StockoutDTO.from_entity(self._stockouts.add(event)))
        return opened
