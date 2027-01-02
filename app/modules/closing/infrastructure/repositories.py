"""Closing module — reads the day's sales and keeps the closings."""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.assistant.infrastructure.reader import SqlShopReader
from app.modules.closing.application.closing import ZERO, Closing, DaySales, PaymentTotal, PreviousDTO, Unsaid
from app.modules.closing.infrastructure.models import DayClosingModel as Model
from app.modules.companies.infrastructure.persistence.models import CompanyModel
from app.modules.emission.domain.enums import Environment
from app.modules.emission.infrastructure.persistence.models import ElectronicDocumentModel as Doc
from app.modules.products.infrastructure.persistence.models import ProductModel
from app.modules.sales.domain.enums import OrderStatus
from app.modules.sales.domain.services import lima_day_bounds, profit
from app.modules.sales.infrastructure.persistence.models import SaleModel, SalesOrderModel
from app.modules.sales.infrastructure.persistence.payments import paid_with


class SqlDayReader:
    def __init__(self, session: Session, environment: Environment) -> None:
        self._s = session
        self._shop = SqlShopReader(session, environment)

    def sales(self, company_id: UUID, day: date) -> DaySales:
        start, end = lima_day_bounds(day, day)
        orders = self._s.execute(select(SalesOrderModel).where(
            SalesOrderModel.company_id == company_id, SalesOrderModel.sold_at >= start, SalesOrderModel.sold_at < end,
            SalesOrderModel.status != OrderStatus.VOIDED.value,
        )).scalars().all()
        docs = self._s.execute(
            select(Doc).where(self._shop.emitted(company_id), self._shop.between(day, day)).order_by(Doc.issued_at)
        ).scalars().all()

        paid: dict[str, tuple[Decimal, int]] = defaultdict(lambda: (ZERO, 0))
        for method, total in [part for o in orders for part in paid_with(o)] + [(d.payment_method, d.total) for d in docs]:
            before, n = paid[method]
            paid[method] = before + total, n + 1

        # What each unit cost when it was sold; a comprobante of test mode sells nothing, so today's cost.
        ids = [o.id for o in orders] + [d.id for d in docs]
        sold = self._s.execute(select(SaleModel).where(SaleModel.company_id == company_id, SaleModel.order_id.in_(ids))).scalars().all()
        costs = {(s.order_id, s.product_id): s.unit_cost for s in sold}
        now = {pid: cost for pid, cost in self._s.execute(
            select(ProductModel.id, ProductModel.unit_cost).where(ProductModel.company_id == company_id)
        ).all()}
        lines: list[tuple[Decimal, Decimal, Decimal | None]] = []
        till = {o.id for o in orders}
        lines += [(Decimal(s.quantity), s.total_amount, s.unit_cost) for s in sold if s.order_id in till]
        for d in docs:
            for x in d.lines:
                quantity = Decimal(x["quantity"])
                pid = UUID(x["product_id"]) if x.get("product_id") else None
                cost = costs.get((d.id, pid), now.get(pid)) if pid else None
                lines.append((quantity, quantity * Decimal(x["unit_price"]), cost))
        known = [(quantity, amount, cost) for quantity, amount, cost in lines if cost]
        without = int(sum((quantity for quantity, _, cost in lines if not cost), ZERO).to_integral_value()) or int(len(known) < len(lines))
        margin, _ = profit(
            net=sum((o.subtotal for o in orders), ZERO) + sum((d.subtotal for d in docs), ZERO),
            known_gross=sum((amount for _, amount, _ in known), ZERO),
            cost=sum((quantity * cost for quantity, _, cost in known), ZERO).quantize(ZERO),
            units_without_cost=without,
        )
        return DaySales(
            total=sum((total for total, _ in paid.values()), ZERO), sales=len(orders) + len(docs),
            payments=[
                PaymentTotal(method=method, total=total, sales=n)
                for method, (total, n) in sorted(paid.items(), key=lambda p: -p[1][0])
            ],
            unsaid=[
                Unsaid(id=d.id, number=f"{d.series}-{d.correlativo}", client_name=d.client_name, total=d.total)
                for d in docs if not d.payment_method
            ],
            profit=margin, units_without_cost=without, test_mode=self._shop.test_mode and bool(docs),
        )


class SqlClosingStore:
    def __init__(self, session: Session) -> None:
        self._s = session

    def _model(self, company_id: UUID, day: date) -> Model | None:
        return self._s.execute(select(Model).where(Model.company_id == company_id, Model.day == day)).scalar_one_or_none()

    def get(self, company_id: UUID, day: date) -> Closing | None:
        m = self._model(company_id, day)
        return Closing(
            opening=m.opening, withdrawn=m.withdrawn, counted=m.counted, note=m.note, cash_sales=m.cash_sales, closed_at=m.closed_at
        ) if m else None

    def before(self, company_id: UUID, day: date) -> PreviousDTO | None:
        row = self._s.execute(
            select(Model.day, Model.counted).where(Model.company_id == company_id, Model.day < day).order_by(Model.day.desc()).limit(1)
        ).first()
        return PreviousDTO(day=row.day, counted=row.counted) if row else None

    def save(self, company_id: UUID, day: date, closing: Closing) -> None:
        # Two phones closing at once: the second one waits and replaces.
        self._s.execute(select(CompanyModel.id).where(CompanyModel.id == company_id).with_for_update())
        m = self._model(company_id, day)
        if m is None:
            m = Model(company_id=company_id, day=day)
            self._s.add(m)
        for name, value in closing.model_dump().items():
            setattr(m, name, value)
        self._s.flush()
