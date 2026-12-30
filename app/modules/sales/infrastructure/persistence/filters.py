"""Sales module — which sale lines count."""
from __future__ import annotations

from uuid import UUID

from sqlalchemy import ColumnElement, or_, select

from app.modules.sales.domain.enums import OrderStatus
from app.modules.sales.infrastructure.persistence.models import SaleModel, SalesOrderModel


def not_voided(company_id: UUID) -> ColumnElement[bool]:
    """Lines that stand. A voided ticket keeps its lines, but nobody bought them: they are
    neither demand for the forecast nor sales in any figure."""
    voided = select(SalesOrderModel.id).where(
        SalesOrderModel.company_id == company_id, SalesOrderModel.status == OrderStatus.VOIDED.value
    )
    return or_(SaleModel.order_id.is_(None), SaleModel.order_id.not_in(voided))
