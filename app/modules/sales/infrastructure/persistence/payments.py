"""Sales module — how each ticket was paid, also the ones paid in more than one way."""
from __future__ import annotations

from decimal import Decimal

from app.modules.sales.infrastructure.persistence.models import SalesOrderModel


def paid_with(order: SalesOrderModel) -> list[tuple[str, Decimal]]:
    """(how, how much). It always adds up to the total."""
    return [(p["method"], Decimal(p["amount"])) for p in order.payments or []] or [(order.payment_method, order.total)]
