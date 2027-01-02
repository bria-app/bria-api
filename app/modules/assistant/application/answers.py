"""Assistant — «Habla con bria».

The AI only says what was asked (`Question`). Every figure in an answer is computed here from the
shop's own records, so bria never makes a number up; without data it says so. Nothing is changed.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from typing import Literal, Protocol, TypeVar
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from app.modules.emission.application.products import ProductOption
from app.shared.domain.text_search import VAGUE, find_named, matches, said_in, words

ZERO = Decimal("0")


class Topic(StrEnum):
    SALES = "sales"
    TOP_PRODUCTS = "top_products"
    PRODUCT_SALES = "product_sales"
    CUSTOMER = "customer"
    STOCK = "stock"
    PRODUCT = "product"
    LOW_STOCK = "low_stock"
    PENDING = "pending"
    ISSUE = "issue"
    RECEIVE = "receive"
    OPEN = "open"
    HELP = "help"
    UNKNOWN = "unknown"


class Period(StrEnum):
    TODAY = "today"
    YESTERDAY = "yesterday"
    THIS_WEEK = "this_week"
    LAST_WEEK = "last_week"
    THIS_MONTH = "this_month"
    LAST_MONTH = "last_month"
    THIS_YEAR = "this_year"
    DATES = "dates"
    UNSAID = "unsaid"


class Screen(StrEnum):
    HOME = "home"
    TILL = "till"
    SALES = "sales"
    ISSUE = "issue"
    PURCHASES = "purchases"
    NEW_PURCHASE = "new_purchase"
    ARRIVAL = "arrival"
    CLOSING = "closing"
    INVENTORY = "inventory"
    SUPPLIERS = "suppliers"
    FORECAST = "forecast"
    REPORTS = "reports"
    NOTICES = "notices"
    SETTINGS = "settings"
    NONE = "none"


class Arrived(BaseModel):
    """«Me llegaron 20 jeans azules»."""

    subject: str = Field(default="", max_length=200)
    quantity: int | None = None
    #: What she paid, as she said it: the sum per unit is made here, never by the AI.
    paid: Decimal | None = None
    paid_for: Literal["each", "dozen", "all"] = "each"
    #: What she will sell each one for.
    price: Decimal | None = None

    @field_validator("paid", "price", mode="before")
    @classmethod
    def _money(cls, value: object) -> object:
        ok = isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < value <= 9_999_999
        return Decimal(str(value)).quantize(Decimal("0.01"), ROUND_HALF_UP) or None if ok else None

    @field_validator("paid_for", mode="before")
    @classmethod
    def _known(cls, value: object) -> object:
        return value if value in ("each", "dozen", "all") else "each"

    @property
    def cost(self) -> Decimal | None:
        """Per unit; None when it was not said, or when it was for all and nobody said how many."""
        units = {"each": 1, "dozen": 12, "all": self.quantity}[self.paid_for]
        if self.paid is None or not units:
            return None
        return (self.paid / units).quantize(Decimal("0.01"), ROUND_HALF_UP) or None

    @field_validator("quantity", mode="before")
    @classmethod
    def _whole(cls, value: object) -> object:
        ok = isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < value <= 99_999 and value == int(value)
        return int(value) if ok else None  # type: ignore[call-overload]


class Question(BaseModel):
    """What the AI understood. Anything odd in it becomes «not said», never an error."""

    transcript: str = Field(default="", max_length=2000)
    topic: Topic = Topic.UNKNOWN
    period: Period = Period.UNSAID
    date_from: date | None = None
    date_to: date | None = None
    subject: str = Field(default="", max_length=200)
    #: Other names shops use for the same thing: «chompa» is somebody else's «suéter».
    also: list[str] = Field(default=[], max_length=8)
    #: The screen she asks to see, besides or instead of an answer.
    screen: Screen = Screen.NONE
    #: She is already saying the sale (a product or a customer), not just asking for the screen.
    sale: bool = False
    #: What came to the shop, with topic «receive».
    arrived: list[Arrived] = Field(default=[], max_length=30)

    @field_validator("date_from", "date_to", mode="before")
    @classmethod
    def _date(cls, value: object) -> object:
        try:
            return date.fromisoformat(value) if isinstance(value, str) else value
        except ValueError:
            return None


@dataclass(frozen=True)
class Sold:
    """Sales of a period: the till's and the comprobantes of «Emitir», which are kept apart."""

    till: Decimal
    till_count: int
    boletas: int
    facturas: int
    emitted: Decimal
    #: Of `boletas` and `facturas`, the ones that are not of a sale of the till.
    emitted_count: int

    @property
    def total(self) -> Decimal:
        return self.till + self.emitted

    @property
    def count(self) -> int:
        return self.till_count + self.emitted_count


@dataclass(frozen=True)
class ProductSold:
    name: str
    units: Decimal
    amount: Decimal
    #: Everything it can be found by: name, description, category, code and the shop's own fields.
    text: str = ""


@dataclass(frozen=True)
class LineSold:
    """One product in one sale."""

    name: str
    day: date
    units: Decimal
    price: Decimal
    emitted: bool
    text: str = ""


@dataclass(frozen=True)
class Purchase:
    customer: str
    day: date
    number: str
    what: str
    total: Decimal


@dataclass(frozen=True)
class ProductStock:
    name: str
    on_hand: int
    price: Decimal
    minimum: int
    suggested: int = 0
    description: str = ""
    #: Category and the shop's own fields (size, colour…), with their names.
    details: tuple[tuple[str, str], ...] = ()
    text: str = ""
    id: UUID | None = None

    def option(self) -> ProductOption:
        assert self.id is not None
        return ProductOption(id=self.id, name=self.name, price=f"{self.price:.2f}" if self.price > 0 else "", stock=self.on_hand)


@dataclass(frozen=True)
class Waiting:
    number: str
    total: Decimal


class ShopReader(Protocol):
    """Read only. Undone and rejected comprobantes and voided tickets never count."""

    test_mode: bool

    def sold(self, company_id: UUID, start: date, end: date) -> Sold: ...
    def products_sold(self, company_id: UUID, start: date, end: date) -> list[ProductSold]: ...
    def lines_sold(self, company_id: UUID) -> list[LineSold]:
        """Latest first."""
        ...

    def purchases(self, company_id: UUID) -> list[Purchase]:
        """With a customer's name, latest first."""
        ...

    def stock(self, company_id: UUID) -> list[ProductStock]: ...
    def waiting(self, company_id: UUID) -> list[Waiting]: ...


class Listener(Protocol):
    def understand(
        self, audio: tuple[bytes, str] | None, text: str, today: date, previous: Question | None, names: list[str],
        brands: list[str] | None = None,
    ) -> Question:
        """`names` and `brands`: what the shop sells, only to recognize the words."""
        ...


class Row(BaseModel):
    label: str
    value: str


class Link(BaseModel):
    label: str
    href: str


class Maybe(BaseModel):
    heard: str
    meant: str


class ArrivalDTO(BaseModel):
    """Something that came, and which product of the shop it can be. None: it is new."""

    said: str
    quantity: int | None
    #: What each one cost and will be sold for; empty when she did not say.
    cost: str = ""
    price: str = ""
    #: «¿Dijiste Levi's?», when a word sounds almost like a brand.
    maybe: Maybe | None = None
    options: list[ProductOption]


class AnswerDTO(BaseModel):
    heard: str
    answer: str
    rows: list[Row] = []
    link: Link | None = None
    #: Where the app goes by itself. Opening a screen changes nothing.
    go: Link | None = None
    #: The same words are a sale: the app has them written on the form of Emitir.
    dictate: bool = False
    #: Goods that came, for the app to write on their screen. Nothing is added until she confirms.
    arrivals: list[ArrivalDTO] = []
    #: Sent back with the next question, so «¿y ayer?» is understood.
    question: Question


def soles(value: Decimal) -> str:
    return f"S/ {value:,.2f}"


def amount(value: Decimal) -> str:
    return f"{value.normalize():f}" if value != value.to_integral_value() else f"{value:,.0f}"


def count(n: int, one: str, many: str) -> str:
    return f"{n:,} {one if n == 1 else many}"


class Findable(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def text(self) -> str: ...


T = TypeVar("T", bound=Findable)


def search(question: Question, items: list[T]) -> tuple[list[T], bool]:
    """What she asks for, and whether it is exactly that. Otherwise, the closest there is."""
    for asked in (question.subject, *question.also):
        found = [x for x in items if matches(asked, x.text or x.name)]
        if found:
            # Another name is the AI's idea: useful, but she is told it is not what she said.
            return found, asked == question.subject
    wanted = words(question.subject)
    named = [w for w in wanted if w.isalpha() and w not in VAGUE]
    scored = [(sum(said_in(w, there) for w in wanted), x) for x in items for there in [words(x.text or x.name)] if any(said_in(w, there) for w in named)]
    best = max((n for n, _ in scored), default=0)
    return ([x for n, x in scored if n == best] if best * 2 >= len(wanted) else []), False


_LABEL = {
    Period.TODAY: "Hoy", Period.YESTERDAY: "Ayer", Period.THIS_WEEK: "Esta semana", Period.LAST_WEEK: "La semana pasada",
    Period.THIS_MONTH: "Este mes", Period.LAST_MONTH: "El mes pasado", Period.THIS_YEAR: "Este año",
}
_MONTHS = "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre".split()


def _day(d: date, today: date) -> str:
    return f"{d.day} de {_MONTHS[d.month - 1]}" + (f" de {d.year}" if d.year != today.year else "")


def dates_of(question: Question, today: date, default: Period) -> tuple[date, date, str]:
    """(first day, last day, how to say it). Weeks start on Monday."""
    period = default if question.period == Period.UNSAID else question.period
    monday, first = today - timedelta(days=today.weekday()), today.replace(day=1)
    if period == Period.DATES:
        start, end = question.date_from or question.date_to, question.date_to or question.date_from
        if start is None or end is None:
            period = default
        else:
            start, end = min(start, end), max(start, end)
            said = f"El {_day(start, today)}" if start == end else f"Del {_day(start, today)} al {_day(end, today)}"
            return start, end, said
    start, end = {
        Period.TODAY: (today, today),
        Period.YESTERDAY: (today - timedelta(days=1), today - timedelta(days=1)),
        Period.THIS_WEEK: (monday, today),
        Period.LAST_WEEK: (monday - timedelta(days=7), monday - timedelta(days=1)),
        Period.THIS_MONTH: (first, today),
        Period.LAST_MONTH: ((first - timedelta(days=1)).replace(day=1), first - timedelta(days=1)),
        Period.THIS_YEAR: (today.replace(month=1, day=1), today),
    }[period]
    return start, end, _LABEL[period]


TEST_NOTE = "Son comprobantes de prueba."
EXAMPLES = "Pregúntame, por ejemplo: ¿cuánto vendí hoy?, ¿qué se vende más este mes?, ¿qué me compró Rosa? o ¿a cuánto está la casaca negra? También puedes decirme: me llegaron 20 jeans azules."
#: The same names as the menu. Fixed here: the AI picks one of these and never writes an address.
SCREENS = {
    Screen.HOME: Link(label="Hoy", href="/dashboard"), Screen.TILL: Link(label="Caja", href="/sales/new"),
    Screen.SALES: Link(label="Ventas", href="/sales"), Screen.ISSUE: Link(label="Emitir", href="/emitir"),
    Screen.PURCHASES: Link(label="Compras", href="/purchases"), Screen.NEW_PURCHASE: Link(label="Nueva compra", href="/purchases/new"),
    Screen.ARRIVAL: Link(label="Llegó mercadería", href="/inventory/llego"), Screen.CLOSING: Link(label="Cierre del día", href="/cierre"),
    Screen.INVENTORY: Link(label="Inventario", href="/inventory"), Screen.SUPPLIERS: Link(label="Proveedores", href="/suppliers"),
    Screen.FORECAST: Link(label="Pronóstico", href="/forecasting"), Screen.REPORTS: Link(label="Reportes", href="/reports"),
    Screen.NOTICES: Link(label="Avisos", href="/notifications"), Screen.SETTINGS: Link(label="Configuración", href="/settings"),
}
MAX_OPTIONS = 6
STOCK_LINK = Link(label="Ver inventario", href="/inventory")


class AskBria:
    def __init__(self, reader: ShopReader) -> None:
        self._reader = reader

    def execute(self, company_id: UUID, question: Question, today: date) -> AnswerDTO:
        answer = {
            Topic.SALES: self._sales, Topic.TOP_PRODUCTS: self._top, Topic.PRODUCT_SALES: self._product_sales,
            Topic.CUSTOMER: self._customer, Topic.STOCK: self._product, Topic.PRODUCT: self._product, Topic.LOW_STOCK: self._low_stock,
            Topic.PENDING: self._pending, Topic.ISSUE: self._issue, Topic.RECEIVE: self._receive, Topic.OPEN: self._open, Topic.HELP: self._help, Topic.UNKNOWN: self._unknown,
        }[question.topic](company_id, question, today)
        answer.heard = question.transcript.strip()
        answer.go = answer.go or SCREENS.get(question.screen)
        return answer

    def _sales(self, company_id: UUID, q: Question, today: date) -> AnswerDTO:
        start, end, said = dates_of(q, today, Period.TODAY)
        sold = self._reader.sold(company_id, start, end)
        if not sold.count and not sold.total:
            return AnswerDTO(heard="", question=q, answer=f"{said} no hay ventas registradas en bria.")
        text = f"{said} vendiste {soles(sold.total)}"
        text += f" en {count(sold.count, 'venta', 'ventas')}." if sold.count else "."
        rows = [
            Row(label=label, value=value) for label, value, show in (
                ("Boletas", str(sold.boletas), sold.boletas), ("Facturas", str(sold.facturas), sold.facturas),
                ("Emitido", soles(sold.emitted), sold.till and sold.emitted), ("En caja", soles(sold.till), sold.till),
            ) if show
        ]
        return AnswerDTO(heard="", question=q, answer=self._noted(text, bool(sold.emitted)), rows=rows)

    def _noted(self, text: str, emitted: bool) -> str:
        return f"{text} {TEST_NOTE}" if emitted and self._reader.test_mode else text

    def _top(self, company_id: UUID, q: Question, today: date) -> AnswerDTO:
        start, end, said = dates_of(q, today, Period.THIS_MONTH)
        best = self._reader.products_sold(company_id, start, end)[:5]
        if not best:
            return AnswerDTO(heard="", question=q, answer=f"{said} no hay ventas registradas en bria.")
        return AnswerDTO(
            heard="", question=q,
            answer=f"{said} lo que más se vendió fue {best[0].name}: {amount(best[0].units)} por {soles(best[0].amount)}.",
            rows=[Row(label=p.name, value=f"{amount(p.units)} · {soles(p.amount)}") for p in best],
        )

    def _product_sales(self, company_id: UUID, q: Question, today: date) -> AnswerDTO:
        if not words(q.subject):
            return self._top(company_id, q, today)
        start, end, said = dates_of(q, today, Period.THIS_MONTH)
        found, exact = search(q, self._reader.products_sold(company_id, start, end))
        if not found:
            return AnswerDTO(heard="", question=q, answer=f"{said} no encuentro ventas de «{q.subject}».")
        if not exact:
            return AnswerDTO(
                heard="", question=q, rows=[Row(label=p.name, value=f"{amount(p.units)} · {soles(p.amount)}") for p in found[:5]],
                answer=f"No encuentro ventas de «{q.subject}». Lo más parecido: de {found[0].name} vendiste {amount(found[0].units)}, por {soles(found[0].amount)}.",
            )
        units, total = sum((p.units for p in found), ZERO), sum((p.amount for p in found), ZERO)
        return AnswerDTO(
            heard="", question=q, answer=f"{said} vendiste {amount(units)} de «{q.subject}», por {soles(total)}.",
            rows=[Row(label=p.name, value=f"{amount(p.units)} · {soles(p.amount)}") for p in found[:5]] if len(found) > 1 else [],
        )

    def _customer(self, company_id: UUID, q: Question, today: date) -> AnswerDTO:
        if not words(q.subject):
            return AnswerDTO(heard="", question=q, answer="¿De qué cliente? Dime su nombre.")
        found = [p for p in self._reader.purchases(company_id) if matches(q.subject, p.customer)]
        if q.period != Period.UNSAID:
            start, end, _ = dates_of(q, today, Period.THIS_YEAR)
            found = [p for p in found if start <= p.day <= end]
        if not found:
            return AnswerDTO(heard="", question=q, answer=f"No encuentro ventas a nombre de «{q.subject}».")
        last, names = found[0], {p.customer for p in found}
        text = f"La última vez, el {_day(last.day, today)}, {last.customer} compró {last.what} por {soles(last.total)}."
        if len(names) > 1:
            text = f"Hay {len(names)} clientes con ese nombre. {text}"
        return AnswerDTO(heard="", question=q, answer=text, rows=[
            Row(label=f"{_day(p.day, today)}{f' · {p.customer}' if len(names) > 1 else ''}", value=soles(p.total)) for p in found[:5]
        ])

    NO_PRODUCTS = "Todavía no tienes productos en el inventario de bria, así que no puedo contarlos. Cuando te llegue mercadería, dímelo y la anotamos."

    def _product(self, company_id: UUID, q: Question, today: date) -> AnswerDTO:
        """By its name or by how it is described: colour, size, brand, category or code."""
        products = self._reader.stock(company_id)
        if not words(q.subject):
            if not products:
                return AnswerDTO(heard="", question=q, answer=self.NO_PRODUCTS, link=STOCK_LINK)
            most = sorted(products, key=lambda p: -p.on_hand)
            return AnswerDTO(
                heard="", question=q, answer=f"Tienes {count(len(products), 'producto', 'productos')} en tu inventario. ¿De cuál quieres saber?",
                rows=[Row(label=p.name, value=self._left(p)) for p in most[:5]], link=STOCK_LINK,
            )
        found, exact = search(q, products)
        lines, known = search(q, self._reader.lines_sold(company_id))
        if not found or (known and not exact):
            # What she only sells through «Emitir» is not in the inventory, but its sales tell its price.
            if lines:
                return self._from_sales(q, lines, known, today, stocked=bool(products))
            if not found:
                where = "tus ventas" if not products else "tu inventario ni en tus ventas"
                return AnswerDTO(heard="", question=q, answer=f"No encuentro «{q.subject}» en {where}.")
        almost = "" if exact else f"No encuentro exactamente «{q.subject}». Lo más parecido: "
        if len(found) == 1:
            p = found[0]
            last = next((x for x in lines if known and x.name == p.name), None)
            rows = [Row(label=label, value=value) for label, value in (("Descripción", p.description), *p.details) if value]
            if last:
                rows.append(Row(label="Última venta", value=f"{_day(last.day, today)} · {soles(last.price)}"))
            return AnswerDTO(heard="", question=q, answer=f"{almost}{p.name}: cuesta {soles(p.price)} y {self._left(p)}.", rows=rows)
        found.sort(key=lambda p: -p.on_hand)
        total = sum(max(p.on_hand, 0) for p in found)
        return AnswerDTO(
            heard="", question=q, link=STOCK_LINK if len(found) > 6 else None,
            answer=f"{almost}{len(found)} productos." if almost else f"De «{q.subject}» hay {len(found)} productos y quedan {total} en total.",
            rows=[Row(label=p.name, value=f"{soles(p.price)} · {self._left(p)}") for p in found[:6]],
        )

    @staticmethod
    def _left(p: ProductStock) -> str:
        return "ya no queda" if p.on_hand <= 0 else "queda 1" if p.on_hand == 1 else f"quedan {p.on_hand}"

    def _from_sales(self, q: Question, lines: list[LineSold], exact: bool, today: date, *, stocked: bool) -> AnswerDTO:
        last = lines[0]
        almost = "" if exact else f"No encuentro exactamente «{q.subject}». Lo más parecido: "
        prices = [x.price for x in lines]
        text = f"{almost}La última venta de {last.name} fue el {_day(last.day, today)}, a {soles(last.price)} cada uno."
        if min(prices) != max(prices):
            text += f" Has vendido entre {soles(min(prices))} y {soles(max(prices))}."
        if q.topic == Topic.STOCK:
            text += " No sé cuántos quedan: no está en tu inventario."
        elif stocked:
            text += " No está en tu inventario."
        return AnswerDTO(heard="", question=q, answer=self._noted(text, last.emitted), rows=[
            Row(label=f"{_day(x.day, today)} · {x.name}", value=f"{amount(x.units)} a {soles(x.price)}") for x in lines[:5]
        ] if len(lines) > 1 else [])

    def _low_stock(self, company_id: UUID, q: Question, today: date) -> AnswerDTO:
        products = self._reader.stock(company_id)
        if not products:
            return AnswerDTO(heard="", question=q, answer=self.NO_PRODUCTS, link=STOCK_LINK)
        low = sorted((p for p in products if p.on_hand <= p.minimum or p.suggested), key=lambda p: (p.on_hand - p.minimum, p.name))
        if not low:
            return AnswerDTO(heard="", question=q, answer="Ningún producto está por acabarse.")
        verb = "Hay 1 producto por acabarse o por pedir" if len(low) == 1 else f"Hay {len(low)} productos por acabarse o por pedir"
        return AnswerDTO(heard="", question=q, answer=f"{verb}. El primero es {low[0].name}.", link=STOCK_LINK, rows=[
            Row(label=p.name, value=f"hay {p.on_hand}" + (f" · pide {p.suggested}" if p.suggested else "")) for p in low[:6]
        ])

    def _pending(self, company_id: UUID, q: Question, today: date) -> AnswerDTO:
        waiting = self._reader.waiting(company_id)
        if not waiting:
            return AnswerDTO(heard="", question=q, answer="Todo está en orden: ningún comprobante espera respuesta de SUNAT.")
        text = "Un comprobante espera" if len(waiting) == 1 else f"{len(waiting)} comprobantes esperan"
        return AnswerDTO(heard="", question=q, answer=f"{text} respuesta de SUNAT.", link=Link(label="Ver comprobantes", href="/emitir"), rows=[
            Row(label=w.number, value=soles(w.total)) for w in waiting[:6]
        ])

    def _issue(self, company_id: UUID, q: Question, today: date) -> AnswerDTO:
        if q.screen not in (Screen.NONE, Screen.ISSUE):  # the screen she named says more than the topic
            return self._open(company_id, q, today)
        if q.sale:
            return AnswerDTO(heard="", question=q, go=SCREENS[Screen.ISSUE], dictate=True, answer="La escribo en Emitir. Revísala antes de emitir.")
        return AnswerDTO(heard="", question=q, go=SCREENS[Screen.ISSUE], answer="Te llevo a Emitir. Dicta ahí la venta y revísala antes de enviarla.")

    def _receive(self, company_id: UUID, q: Question, today: date) -> AnswerDTO:
        came = [x for x in q.arrived if words(x.subject)]
        if not came and q.screen not in (Screen.NONE, Screen.ARRIVAL):  # the supplier's invoice has its own screen
            return self._open(company_id, q, today)
        products = self._reader.stock(company_id) if came else []
        arrivals = [
            ArrivalDTO(said=x.subject.strip(), quantity=x.quantity, cost=str(x.cost or ""), price=str(x.price or ""), options=[p.option() for p in find_named(x.subject, products)[:MAX_OPTIONS]])
            for x in came
        ]
        if not arrivals:
            text = "Vamos a anotar lo que llegó. Dime qué es y cuántos, o búscalo ahí."
        elif len(arrivals) > 1:
            text = f"Anoté {len(arrivals)} productos. Revísalos y confirma para sumarlos a tu inventario."
        elif not arrivals[0].options:
            text = f"«{arrivals[0].said}» no está en tu inventario. Te lo dejo listo para crearlo."
        elif len(arrivals[0].options) == 1:
            text = f"Encontré {arrivals[0].options[0].name}. Revisa la cantidad y confirma."
        else:
            text = f"Tienes {len(arrivals[0].options)} productos parecidos a «{arrivals[0].said}». Elige cuál es."
        return AnswerDTO(heard="", question=q, answer=text, go=SCREENS[Screen.ARRIVAL], arrivals=arrivals)

    def _open(self, company_id: UUID, q: Question, today: date) -> AnswerDTO:
        screen = SCREENS.get(q.screen)
        if screen is None:
            names = ", ".join(s.label for s in SCREENS.values())
            return AnswerDTO(heard="", question=q, answer=f"¿A qué pantalla te llevo? Puedo abrir: {names}.")
        return AnswerDTO(heard="", question=q, answer=f"Abro {screen.label}.")

    def _help(self, company_id: UUID, q: Question, today: date) -> AnswerDTO:
        return AnswerDTO(heard="", question=q, answer=EXAMPLES)

    def _unknown(self, company_id: UUID, q: Question, today: date) -> AnswerDTO:
        said = "Eso todavía no lo sé responder." if q.transcript.strip() else "No te escuché bien."
        return AnswerDTO(heard="", question=q, answer=f"{said} {EXAMPLES}")
