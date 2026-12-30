"""Sales module domain — pure helpers (time zone, numbering, profit)."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from app.modules.sales.domain.enums import SalesDocumentType

# Store business day is Peru time; timestamps are stored in UTC.
LIMA = ZoneInfo("America/Lima")


def lima_today() -> date:
    return datetime.now(LIMA).date()


def lima_date(moment: datetime) -> date:
    """Lima calendar day of a timestamp; a naive one is taken as UTC (how it is stored)."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(LIMA).date()


def lima_day_bounds(start: date, end: date) -> tuple[datetime, datetime]:
    """[start 00:00, end+1 00:00) in Lima time, as aware datetimes."""
    return (
        datetime.combine(start, time.min, tzinfo=LIMA),
        datetime.combine(end + timedelta(days=1), time.min, tzinfo=LIMA),
    )


def nota_venta_number(order_number: int) -> str:
    return f"NV-{order_number:06d}"


def document_number(
    document_type: str, order_number: int, series: str | None, correlativo: int | None
) -> str:
    """B001-00000012 / F001-00000003 for comprobantes, NV-000045 for internal tickets."""
    if document_type != SalesDocumentType.NOTA_VENTA and series and correlativo:
        return f"{series}-{correlativo:08d}"
    return nota_venta_number(order_number)


_WITH_IGV = Decimal("1.18")


def profit(
    *, net: Decimal, known_gross: Decimal, cost: Decimal, units_without_cost: int
) -> tuple[Decimal | None, Decimal]:
    """What the sales left without IGV, and the net revenue it is measured against.

    A product saved without its cost has cost 0: counting it would call the whole price profit. Those
    units are left out of both figures; with no known cost at all there is no profit to tell (None).
    ``known_gross`` is what the units with a cost were sold for, IGV included.
    """
    if not units_without_cost:
        return net - cost, net
    base = (known_gross / _WITH_IGV).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return (base - cost if base > 0 else None), base
