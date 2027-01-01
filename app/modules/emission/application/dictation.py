"""Emission module — a spoken sale turned into a draft for the form.

The AI only writes down what it heard. Everything that must be right (unit prices, DNI/RUC,
which comprobante corresponds) is worked out here, and whatever is not certain becomes a doubt
for the person to settle: with one tap when it is a price that can be read two ways. A dictation
never saves or issues anything.
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from typing import Annotated, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, BeforeValidator, Field, ValidationError

from app.modules.emission.application.products import ProductOption, ShopProduct, options_for
from app.modules.invoicing.domain.enums import DocumentType
from app.modules.invoicing.domain.services import is_valid_dni, is_valid_ruc
from app.modules.sales.domain.enums import PaymentMethod
from app.modules.vocabulary.domain.words import Words
from app.shared.domain.errors import ConflictError
from app.shared.domain.text_search import words

CENT = Decimal("0.01")
MAX_LINES = 50
MAX_DOUBTS = 6
#: Extra listens for a DNI or RUC that does not add up.
MAX_REREADS = 2

NOT_UNDERSTOOD = "No se entendió el audio. Inténtalo otra vez, un poco más despacio, o escribe la venta."


class DictationFailedError(ConflictError):
    """The audio could not be read. The form keeps working, so it is never a dead end."""


class CurrentLine(BaseModel):
    description: str = Field(max_length=250)
    quantity: str = Field(max_length=12)
    unit_price: str = Field(max_length=12)
    product_id: UUID | None = None


class CurrentDraft(BaseModel):
    """What the form already holds, so a second voice note can add to it or correct it."""

    document_type: Literal["boleta", "factura"]
    client_doc_number: str = Field(default="", max_length=11)
    client_name: str = Field(default="", max_length=250)
    client_address: str = Field(default="", max_length=250)
    client_phone: str = Field(default="", max_length=15)
    payment: str = Field(default="", max_length=15)
    lines: list[CurrentLine] = Field(default_factory=list, max_length=50)


class DictationContext(BaseModel):
    #: Brands that may be heard; the shop's own first.
    brands: list[str] = Field(default_factory=list)
    #: What this shop sells, to recognise the words: names only, never prices or customers.
    known_products: list[str] = Field(default_factory=list)
    current: CurrentDraft | None = None
    #: The sale written instead of said; then there is no audio.
    text: str = ""


class Interpreter(Protocol):
    def interpret(self, audio: bytes, mime_type: str, context: DictationContext) -> object:
        """What was heard, shaped like `Heard`. Raises DictationFailedError."""
        ...

    def read_number(self, audio: bytes, mime_type: str, *, ruc: bool) -> str:
        """Listens again, only for the customer's number. Raises DictationFailedError."""
        ...


def one_line(value: object, limit: int = 250) -> str:
    """Text from outside as one clean line (control characters are not valid in XML)."""
    text = re.sub(r"[\x00-\x1f\x7f\ud800-\udfff\ufffe\uffff]", " ", value) if isinstance(value, str) else ""
    return " ".join(text.split())[:limit].strip()


def _number(value: object) -> Decimal | None:
    """A usable positive number, or nothing: a guess here would end up on a comprobante."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = Decimal(str(value))
    return number if number.is_finite() and 0 < number <= 9_999_999 else None


def _payment(value: object) -> str:
    """One of the ways the till knows, or nothing."""
    return value if isinstance(value, str) and value in set(PaymentMethod) else ""


Text = Annotated[str, BeforeValidator(one_line)]
Number = Annotated[Decimal | None, BeforeValidator(_number)]


class HeardLine(BaseModel):
    description: Text = ""
    quantity: Number = None
    amount: Number = None
    amount_is: Literal["each", "total", "unclear"] = "unclear"


class Heard(BaseModel):
    transcript: Annotated[str, BeforeValidator(lambda v: one_line(v, 1000))] = ""
    document_type: Literal["boleta", "factura", "unknown"] = "unknown"
    client_doc_number: Text = ""
    client_name: Text = ""
    client_address: Text = ""
    client_phone: Text = ""
    payment: Annotated[str, BeforeValidator(_payment)] = ""
    lines: list[HeardLine] = Field(default_factory=list)
    doubts: list[Text] = Field(default_factory=list)
    intent: Literal["sale", "other"] = "sale"


class PartDTO(BaseModel):
    quantity: str
    unit_price: str


class PriceChoiceDTO(BaseModel):
    """«Dos pantalones, 250»: both readings, already worked out, to pick with one tap."""

    amount: str
    each: list[PartDTO]
    total: list[PartDTO]


class MaybeDTO(BaseModel):
    """«¿Dijiste Levi's?»"""

    heard: str
    meant: str


class DraftLineDTO(BaseModel):
    description: str
    maybe: MaybeDTO | None = None
    quantity: str
    unit_price: str  # empty when it has to be typed or chosen
    choice: PriceChoiceDTO | None = None
    #: The product of the inventory it is, or the ones it can be, to pick with one tap.
    product: ProductOption | None = None
    options: list[ProductOption] = []


class DictationDTO(BaseModel):
    transcript: str
    document_type: DocumentType
    client_doc_number: str
    client_name: str
    client_address: str
    client_phone: str
    lines: list[DraftLineDTO]
    doubts: list[str]
    #: How she was paid; empty when she did not say.
    payment: str = ""
    #: Not a sale: she asked for something else («llévame al inicio»). The rest is empty.
    other: bool = False


def _plain(value: Decimal) -> str:
    text = f"{value:f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def share(amount: Decimal, quantity: Decimal) -> list[PartDTO]:
    """`amount` for everything, as prices per unit that add up to it exactly.

    100 for 3 is 2 at 33.33 and 1 at 33.34: no cent is lost. Empty when it cannot be done.
    """
    low = (amount / quantity).quantize(CENT, ROUND_DOWN)
    if not low:
        return []
    if (low * quantity).quantize(CENT, ROUND_HALF_UP) == amount:
        return [PartDTO(quantity=_plain(quantity), unit_price=str(low))]
    if quantity != quantity.to_integral_value():
        return []
    dearer = (amount - low * quantity) / CENT  # how many units carry one more cent
    return [
        PartDTO(quantity=_plain(quantity - dearer), unit_price=str(low)),
        PartDTO(quantity=_plain(dearer), unit_price=str(low + CENT)),
    ]


class Products:
    """Which product of the inventory each line is. Without inventory, none."""

    def __init__(self, catalog: Sequence[ShopProduct], current: CurrentDraft | None) -> None:
        self._catalog = catalog
        # What was already settled on the form stays, whatever else is called alike.
        by_id = {p.id: p for p in catalog}
        self._settled = {
            tuple(words(x.description)): by_id[x.product_id]
            for x in (current.lines if current else []) if x.product_id in by_id
        }

    def of(self, description: str) -> tuple[ProductOption | None, list[ProductOption]]:
        settled = self._settled.get(tuple(words(description)))
        if settled:
            return settled.option(), []
        found = options_for(description, self._catalog)
        return (found[0], []) if len(found) == 1 else (None, found)


def _lines(heard: HeardLine, doubts: list[str], products: Products) -> list[DraftLineDTO]:
    product, options = products.of(heard.description)
    name = heard.description or "un producto"
    if not heard.description:
        doubts.append("Falta decir qué vendiste.")
    quantity = heard.quantity.quantize(Decimal("0.001"), ROUND_HALF_UP) if heard.quantity else None
    if not quantity:
        quantity = Decimal(1)
        doubts.append(f"No escuché la cantidad de «{name}». Puse 1.")
    amount = heard.amount.quantize(CENT, ROUND_HALF_UP) if heard.amount else None

    def line(parts: list[PartDTO]) -> list[DraftLineDTO]:
        return [DraftLineDTO(description=heard.description, product=product, options=options, **part.model_dump()) for part in parts]

    unpriced = DraftLineDTO(description=heard.description, quantity=_plain(quantity), unit_price="", product=product, options=options)
    if not amount and product and product.price:
        return line([PartDTO(quantity=_plain(quantity), unit_price=product.price)])  # hers, from the inventory
    if not amount and options:
        return [unpriced]  # picking which one it is brings its price
    if not amount:
        doubts.append(f"No escuché el precio de «{name}».")
        return [unpriced]
    each = [PartDTO(quantity=_plain(quantity), unit_price=str(amount))]
    if quantity == 1 or heard.amount_is == "each":
        return line(each)
    total = share(amount, quantity)
    if not total:
        doubts.append(f"S/ {amount} por {_plain(quantity)} «{name}» no da un precio exacto. Escribe el precio de cada uno.")
        return [unpriced]
    if heard.amount_is == "total":
        return line(total)
    unpriced.choice = PriceChoiceDTO(amount=str(amount), each=each, total=total)
    return [unpriced]


def _phone(value: str) -> str:
    """The digits of a mobile number, without Peru's country code. It may still be incomplete."""
    digits = re.sub(r"\D", "", value)
    if len(digits) == 11:
        digits = digits.removeprefix("51")
    return digits


def _expects_ruc(heard: Heard, number: str) -> bool:
    return heard.document_type == "factura" or len(number) >= 11 or (heard.document_type == "unknown" and len(number) > 8)


def _client_number(heard: Heard, more_readings: Sequence[str], doubts: list[str]) -> tuple[str, bool]:
    """(DNI or RUC, whether it is a RUC). A RUC carries a check digit, so among several readings the
    one that adds up is the good one. Digits are never guessed: what does not add up is asked."""
    first = re.sub(r"\D", "", heard.client_doc_number)
    if not first:
        return "", heard.document_type == "factura"
    is_ruc = _expects_ruc(heard, first)
    size, name = (11, "RUC") if is_ruc else (8, "DNI")
    valid = is_valid_ruc if is_ruc else is_valid_dni
    readings = [first, *more_readings]
    good = next((n for n in readings if valid(n)), None)
    if good:
        return good, is_ruc
    number = min(readings, key=lambda n: abs(len(n) - size))  # the easiest one to correct
    if len(number) == size:
        doubts.append(f"El {name} {number} no es válido: algún dígito se oyó mal. Compáralo con el del cliente.")
    else:
        doubts.append(f"El {name} tiene {size} dígitos y escuché {len(number)}: {number[:20]}. Corrígelo.")
    # A longer one is not cut: it would look complete and belong to somebody else.
    return (number if len(number) <= size else ""), is_ruc


def build_draft(
    heard: Heard, current: CurrentDraft | None = None, more_readings: Sequence[str] = (), catalog: Sequence[ShopProduct] = ()
) -> DictationDTO:
    if not (heard.lines or heard.client_doc_number or heard.client_name or heard.client_phone):
        raise DictationFailedError(message=NOT_UNDERSTOOD)
    doubts: list[str] = []
    # A RUC always means factura; without one, what was said decides.
    number, factura = _client_number(heard, more_readings, doubts)
    if factura and heard.document_type == "boleta":
        doubts.append("Dijiste boleta, pero con un RUC corresponde factura.")
    phone = _phone(heard.client_phone)
    if phone and not re.fullmatch(r"9\d{8}", phone):
        doubts.append(f"El celular {phone} no tiene 9 dígitos que empiecen con 9. Revísalo.")
        # Never cut a longer one down to 9: it would look right and reach somebody else.
        phone = phone if len(phone) < 9 else ""
    products = Products(catalog, current)
    lines = [draft for line in heard.lines for draft in _lines(line, doubts, products)]
    if not lines and current and current.lines:
        # Only the customer was dictated: what was already on the form stays.
        lines = [
            DraftLineDTO(**line.model_dump(exclude={"product_id"}), product=products.of(line.description)[0] if line.product_id else None)
            for line in current.lines
        ]
    if not lines:
        doubts.append("No escuché qué vendiste.")
    if len(lines) > MAX_LINES:
        doubts.append(f"Solo entraron los primeros {MAX_LINES} productos.")
    doubts += [d for d in heard.doubts if d]
    return DictationDTO(
        transcript=heard.transcript,
        document_type=DocumentType.FACTURA if factura else DocumentType.BOLETA,
        client_doc_number=number,
        client_name=heard.client_name,
        client_address=heard.client_address if factura else "",
        client_phone=phone,
        lines=lines[:MAX_LINES],
        doubts=doubts[:MAX_DOUBTS],
        payment=heard.payment,
    )


def _in_her_words(heard: Heard, words: Words) -> Heard:
    return heard.model_copy(update={"lines": [
        line.model_copy(update={"description": words.fix(line.description)}) for line in heard.lines
    ]})


def _with_doubts(draft: DictationDTO, words: Words) -> DictationDTO:
    for line in draft.lines:
        doubt = None if line.product else words.doubt(line.description)
        line.maybe = MaybeDTO(heard=doubt.heard, meant=doubt.meant) if doubt else None
    return draft


class DictateDocument:
    def __init__(self, interpreter: Interpreter) -> None:
        self._interpreter = interpreter

    def execute(
        self, audio: bytes, mime_type: str, context: DictationContext, catalog: Sequence[ShopProduct] = (), words: Words | None = None
    ) -> DictationDTO:
        words = words or Words([], {}, [p.name for p in catalog])
        try:
            heard = Heard.model_validate(self._interpreter.interpret(audio, mime_type, context))
        except ValidationError as error:
            raise DictationFailedError(message=NOT_UNDERSTOOD) from error
        # A correction comes back with the lines of the form, so there only the intent tells.
        if heard.intent == "other" and (context.current or not heard.lines):
            return DictationDTO(
                transcript=heard.transcript, document_type=DocumentType.BOLETA, client_doc_number="", client_name="",
                client_address="", client_phone="", lines=[], doubts=[], other=True,
            )
        heard = _in_her_words(heard, words)
        return _with_doubts(
            build_draft(heard, context.current, self._read_again(heard, audio, mime_type) if audio else [], catalog), words
        )

    def _read_again(self, heard: Heard, audio: bytes, mime_type: str) -> list[str]:
        """More readings of a number that cannot be right, until one is. Usually none is needed."""
        number = re.sub(r"\D", "", heard.client_doc_number)
        ruc = _expects_ruc(heard, number)
        valid = is_valid_ruc if ruc else is_valid_dni
        readings: list[str] = []
        while number and not valid(number) and len(readings) < MAX_REREADS:
            try:
                number = self._interpreter.read_number(audio, mime_type, ruc=ruc)
            except DictationFailedError:
                break  # the sale was understood: the number is left to be corrected by hand
            readings.append(number)
            number = number or "?"
        return [n for n in readings if n]
