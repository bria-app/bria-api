"""«Camisa verde, marca Pionier, talla M, costó 35, la vendo a 60»: what was heard, never trusted as it comes."""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Any, Literal, Protocol

from pydantic import BaseModel, BeforeValidator, Field

from app.modules.emission.application.dictation import one_line

MAX_ITEMS = 20


def _money(value: object) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    n = Decimal(str(value))
    if not n.is_finite() or not 0 < n <= 9_999_999:
        return None
    return n.quantize(Decimal("0.01"), ROUND_HALF_UP) or None


def _count(value: object) -> int | None:
    n = _money(value)
    return int(n) if n is not None and n == int(n) and n <= 99_999 else None


Text = Annotated[str, BeforeValidator(lambda v: one_line(v, 200))]
Short = Annotated[str, BeforeValidator(lambda v: one_line(v, 60))]
Amount = Annotated[Decimal | None, BeforeValidator(_money)]


class HeardField(BaseModel):
    field: Short = ""
    value: Text = ""


class HeardItem(BaseModel):
    name: Text = ""
    category: Short = ""
    quantity: Annotated[int | None, BeforeValidator(_count)] = None
    cost: Amount = None
    cost_for: Literal["each", "all", "dozen"] = "each"
    price: Amount = None
    fields: list[HeardField] = Field(default_factory=list)

    @property
    def each_cost(self) -> Decimal | None:
        if self.cost is None or self.cost_for == "each":
            return self.cost
        among = 12 if self.cost_for == "dozen" else self.quantity
        return (self.cost / among).quantize(Decimal("0.01"), ROUND_HALF_UP) or None if among else None


class HeardIntake(BaseModel):
    transcript: Annotated[str, BeforeValidator(lambda v: one_line(v, 1000))] = ""
    intent: Literal["items", "change", "same", "new_field", "other"] = "other"
    items: list[HeardItem] = Field(default_factory=list)
    #: «a las blusas agrégales tipo de cuello»
    field_category: Short = ""
    field_label: Short = ""


class IntakeContext(BaseModel):
    #: Category → the names of its fields, with the options of those that have them.
    categories: dict[str, list[str]]
    brands: list[str] = []
    #: The last garment, to complete it or to repeat it in another size.
    last: dict[str, Any] | None = None
    text: str = ""


class IntakeListener(Protocol):
    def listen(self, audio: tuple[bytes, str] | None, context: IntakeContext) -> object:
        """Shaped like `HeardIntake`. Raises DictationFailedError."""
        ...
