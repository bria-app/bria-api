"""Inventory module — goods that came, counted by hand (no supplier document)."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel

from app.modules.inventory.application.ports import InboundCosting
from app.modules.inventory.domain.entities import InventoryMovement
from app.modules.inventory.domain.enums import MovementType
from app.modules.inventory.domain.repositories import InventoryMovementRepository
from app.modules.products.domain.exceptions import ProductNotFoundError
from app.modules.products.domain.repositories import ProductRepository
from app.shared.domain.value_objects import Quantity

ARRIVAL_REFERENCE = "arrival"


@dataclass(frozen=True)
class NewProduct:
    name: str
    price: Decimal
    barcode: str | None = None


@dataclass(frozen=True)
class ArrivalLine:
    quantity: int
    #: One the shop already has, or a new one.
    product: UUID | NewProduct
    #: What each one cost, when she says it.
    unit_cost: Decimal | None = None


class ArrivedDTO(BaseModel):
    product_id: UUID
    name: str
    added: int
    stock: int


class ReceiveGoods:
    """All or nothing. The same `request_id` again (double tap, lost answer) adds nothing more."""

    def __init__(
        self,
        products: ProductRepository,
        movements: InventoryMovementRepository,
        create: Callable[[UUID, NewProduct], UUID],
        costing: InboundCosting,
    ) -> None:
        self._products = products
        self._movements = movements
        self._create = create
        self._costing = costing

    def execute(self, company_id: UUID, request_id: UUID, lines: list[ArrivalLine]) -> list[ArrivedDTO]:
        self._movements.lock(company_id)
        done = self._movements.list_by_reference(company_id, ARRIVAL_REFERENCE, request_id)
        if not done:
            now = datetime.now(timezone.utc)
            for line in lines:
                product_id = self._create(company_id, line.product) if isinstance(line.product, NewProduct) else line.product
                product = self._products.get_by_id(product_id)
                if product is None or product.company_id != company_id:
                    raise ProductNotFoundError(product_id)
                if line.unit_cost:  # before the movement: the average weighs what there was
                    self._costing.apply(company_id, product_id, line.quantity, line.unit_cost)
                done.append(self._movements.add(InventoryMovement(
                    company_id=company_id, product_id=product_id, movement_type=MovementType.INBOUND,
                    quantity=Quantity(line.quantity), reason="Llegó mercadería", occurred_at=now,
                    # Nobody said what it cost: valued at what it costs on average, which does not change.
                    unit_cost=line.unit_cost or product.unit_cost.amount, reference_type=ARRIVAL_REFERENCE, reference_id=request_id,
                )))
        stock = self._movements.stock_by_product(company_id)
        names = {m.product_id: p.name for m in done if (p := self._products.get_by_id(m.product_id))}
        return [
            ArrivedDTO(product_id=m.product_id, name=names.get(m.product_id, ""), added=m.quantity.value, stock=stock.get(m.product_id, 0))
            for m in done
        ]
