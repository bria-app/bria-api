"""Inventory module — presentation DI providers and enum parsers."""
from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from uuid import UUID

from fastapi import Depends
from sqlalchemy.orm import Session

from app.modules.inventory.application.use_cases.arrival import NewProduct
from app.modules.inventory.domain.enums import MovementType, ReplenishmentStatus
from app.modules.inventory.infrastructure.adapters.costing import (
    SqlInboundCosting,
    SqlStockReader,
)
from app.modules.inventory.infrastructure.persistence.overview import SqlInventoryOverviewQuery
from app.modules.inventory.infrastructure.persistence.repositories import (
    SqlInventoryMovementRepository,
    SqlReplenishmentRepository,
    SqlStockoutEventRepository,
    SqlStockSnapshotRepository,
)
from app.modules.products.application.use_cases.product import CreateProduct
from app.modules.products.infrastructure.adapters.stock import SqlProductCodeGenerator
from app.modules.products.infrastructure.persistence.repositories import (
    SqlProductRepository,
)
from app.shared.domain.errors import ValidationError
from app.shared.infrastructure.database import get_db


def get_product_repository(db: Session = Depends(get_db, scope="function")) -> SqlProductRepository:
    return SqlProductRepository(db)


def get_product_creator(db: Session = Depends(get_db, scope="function")) -> Callable[[UUID, NewProduct], UUID]:
    use_case = CreateProduct(SqlProductRepository(db), SqlProductCodeGenerator(db))

    def create(company_id: UUID, new: NewProduct) -> UUID:
        saved = use_case.execute(
            company_id, sku=None, name=new.name, unit_cost=Decimal("0"), unit_price=new.price, barcode=new.barcode
        )
        assert saved.id is not None
        return saved.id

    return create


def get_movement_repository(
    db: Session = Depends(get_db, scope="function"),
) -> SqlInventoryMovementRepository:
    return SqlInventoryMovementRepository(db)


def get_snapshot_repository(
    db: Session = Depends(get_db, scope="function"),
) -> SqlStockSnapshotRepository:
    return SqlStockSnapshotRepository(db)


def get_replenishment_repository(
    db: Session = Depends(get_db, scope="function"),
) -> SqlReplenishmentRepository:
    return SqlReplenishmentRepository(db)


def get_stockout_repository(
    db: Session = Depends(get_db, scope="function"),
) -> SqlStockoutEventRepository:
    return SqlStockoutEventRepository(db)


def get_inbound_costing(db: Session = Depends(get_db, scope="function")) -> SqlInboundCosting:
    return SqlInboundCosting(db)


def get_stock_reader(db: Session = Depends(get_db, scope="function")) -> SqlStockReader:
    return SqlStockReader(db)


def get_overview_query(db: Session = Depends(get_db, scope="function")) -> SqlInventoryOverviewQuery:
    return SqlInventoryOverviewQuery(db)


def parse_movement_type(value: str) -> MovementType:
    try:
        return MovementType(value)
    except ValueError as exc:
        valid = ", ".join(t.value for t in MovementType)
        raise ValidationError(
            message=f"El tipo de movimiento «{value}» no existe. Elige uno de: {valid}."
        ) from exc


def parse_replenishment_status(value: str) -> ReplenishmentStatus:
    try:
        return ReplenishmentStatus(value)
    except ValueError as exc:
        valid = ", ".join(s.value for s in ReplenishmentStatus)
        raise ValidationError(
            message=f"El estado «{value}» no existe. Elige uno de: {valid}."
        ) from exc
