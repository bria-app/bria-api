"""«Cierre del día»: what came in, what it left and how much cash there should be in the drawer.

Sales come from the till and from «Emitir», each counted once. Nothing here changes a sale.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from pydantic import BaseModel

from app.modules.sales.domain.enums import PaymentMethod
from app.shared.domain.errors import ValidationError

ZERO = Decimal("0.00")


class PaymentTotal(BaseModel):
    #: Empty: comprobantes of «Emitir» where nobody said how they were paid.
    method: str
    total: Decimal
    sales: int


class Unsaid(BaseModel):
    """A comprobante without its payment, to say it with one tap."""

    id: UUID
    number: str
    client_name: str
    total: Decimal


class DaySales(BaseModel):
    total: Decimal
    sales: int
    payments: list[PaymentTotal]
    unsaid: list[Unsaid]
    #: Without IGV; None when no unit sold has its cost written.
    profit: Decimal | None
    units_without_cost: int
    #: Comprobantes of test mode are among them.
    test_mode: bool

    @property
    def cash(self) -> Decimal:
        return sum((p.total for p in self.payments if p.method == PaymentMethod.EFECTIVO), ZERO)


class Count(BaseModel):
    """What she counted at the end of the day."""

    opening: Decimal
    withdrawn: Decimal
    counted: Decimal
    note: str = ""


class Closing(Count):
    #: Cash sales when she counted: later ones are not in what she counted.
    cash_sales: Decimal
    closed_at: datetime


class PreviousDTO(BaseModel):
    day: date
    counted: Decimal


class ClosingDTO(Count):
    expected: Decimal
    #: Counted minus expected: above zero there is money left over.
    difference: Decimal
    closed_at: datetime
    #: The cash sales changed after she counted.
    outdated: bool


class DayDTO(DaySales):
    day: date
    cash_sales: Decimal
    closing: ClosingDTO | None
    #: What was counted at the last closing, to start from it.
    previous: PreviousDTO | None


class DayReader(Protocol):
    def sales(self, company_id: UUID, day: date) -> DaySales: ...


class ClosingStore(Protocol):
    def get(self, company_id: UUID, day: date) -> Closing | None: ...
    def before(self, company_id: UUID, day: date) -> PreviousDTO | None: ...
    def save(self, company_id: UUID, day: date, closing: Closing) -> None: ...


class CloseDay:
    def __init__(self, reader: DayReader, store: ClosingStore) -> None:
        self._reader = reader
        self._store = store

    def read(self, company_id: UUID, day: date) -> DayDTO:
        sales = self._reader.sales(company_id, day)
        kept = self._store.get(company_id, day)
        closing = None
        if kept:
            expected = kept.opening + kept.cash_sales - kept.withdrawn
            closing = ClosingDTO(
                **kept.model_dump(exclude={"cash_sales"}), expected=expected, difference=kept.counted - expected,
                outdated=kept.cash_sales != sales.cash,
            )
        return DayDTO(
            **sales.model_dump(), day=day, cash_sales=sales.cash, closing=closing, previous=self._store.before(company_id, day)
        )

    def close(self, company_id: UUID, day: date, count: Count, now: datetime, today: date) -> DayDTO:
        if day > today:
            raise ValidationError(message="Ese día todavía no llega.")
        cash = self._reader.sales(company_id, day).cash
        self._store.save(company_id, day, Closing(**count.model_dump(), cash_sales=cash, closed_at=now))
        return self.read(company_id, day)
