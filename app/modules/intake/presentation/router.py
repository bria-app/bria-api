"""Intake module — «Inventariar»: scan, say what it is, review and save."""
from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Form, Response, UploadFile
from pydantic import AfterValidator, BaseModel, Field, model_validator
from pydantic import ValidationError as InvalidBody
from sqlalchemy.orm import Session

from app.modules.companies.infrastructure.persistence.models import UserModel
from app.modules.custom_fields.domain.entities import slugify
from app.modules.emission.application.dictation import NOT_UNDERSTOOD, DictationFailedError, one_line
from app.modules.intake.application.voice import MAX_ITEMS, HeardIntake, HeardItem, IntakeContext, IntakeListener
from app.modules.intake.domain.templates import DESCRIPTIVE, TEMPLATES, Template
from app.modules.intake.infrastructure.catalog import MAX_FIELDS, Catalog, FieldPlan
from app.modules.intake.infrastructure.listener import GeminiIntakeListener
from app.modules.intake.infrastructure.models import IntakeItemModel, IntakeListModel
from app.modules.intake.infrastructure.service import Intake
from app.modules.products.domain.entities import Category
from app.modules.vocabulary.domain.words import plain
from app.modules.vocabulary.infrastructure.repository import SqlVocabulary
from app.shared.domain.errors import ConflictError, ForbiddenError, ValidationError
from app.shared.domain.text_search import words
from app.shared.infrastructure.database import get_db
from app.shared.presentation.audio import read_voice
from app.shared.presentation.deps import AuthenticatedUser, require_company_access

router = APIRouter()

Name = Annotated[str, Field(max_length=200), AfterValidator(one_line)]
Label = Annotated[str, Field(min_length=1, max_length=60), AfterValidator(one_line)]
Money = Annotated[Decimal, Field(ge=0, le=9_999_999, decimal_places=2)]


def counter(user: AuthenticatedUser = Depends(require_company_access)) -> AuthenticatedUser:
    if not user.may("take_stock"):
        raise ForbiddenError(message="Tu usuario no puede inventariar. Pídele permiso al administrador.")
    return user


def manager(user: AuthenticatedUser = Depends(counter)) -> AuthenticatedUser:
    if not user.manages:
        raise ForbiddenError(message="Solo el administrador puede cambiar las categorías y sus datos.")
    return user


def get_intake_listener() -> IntakeListener:
    return GeminiIntakeListener()


class ItemDTO(BaseModel):
    id: UUID
    product_id: UUID | None
    barcode: str | None
    name: str
    #: As it will be called in the shop, with its colour and size.
    full_name: str
    quantity: int
    unit_cost: str | None
    unit_price: str | None
    category_id: UUID | None
    attributes: dict[str, Any]
    group_id: UUID | None
    missing: list[str]


class ListDTO(BaseModel):
    id: UUID
    status: str
    by: str
    supplier_id: UUID | None
    units: int
    items: list[ItemDTO]


class FieldDTO(BaseModel):
    key: str
    label: str
    type: str
    options: list[str]
    required: bool
    #: Of every garment or of a wider category: it is not taken out of this one alone.
    everywhere: bool


class CategoryDTO(BaseModel):
    id: UUID
    name: str
    fields: list[FieldDTO]


class TemplateDTO(BaseModel):
    id: str
    name: str
    fields: list[str]


class IntakeDTO(BaseModel):
    mine: ListDTO | None
    waiting: list[ListDTO]
    categories: list[CategoryDTO]
    #: Of garments without any category: what every one asks for.
    fields: list[FieldDTO]
    #: Kinds of garment the shop has not set up yet.
    templates: list[TemplateDTO]
    can_save: bool
    can_see_costs: bool
    can_see_suppliers: bool
    can_manage: bool


class ScanRequest(BaseModel):
    #: Made by the app for each scan; also the id of the item when it is the first one.
    scan_id: UUID
    barcode: str = Field(min_length=1, max_length=64)


class ScanDTO(BaseModel):
    item: ItemDTO | None


class ItemRequest(BaseModel):
    name: Name = ""
    barcode: str | None = Field(default=None, max_length=64)
    quantity: int = Field(default=1, gt=0, le=99_999)
    unit_cost: Money | None = None
    unit_price: Money | None = None
    category_id: UUID | None = None
    attributes: dict[Annotated[str, Field(max_length=60)], str | int | float | bool | None] = Field(default_factory=dict, max_length=60)
    group_id: UUID | None = None


class SupplierRequest(BaseModel):
    list_id: UUID | None = None
    supplier_id: UUID | None


class FieldPlanRequest(BaseModel):
    label: Label
    key: str | None = Field(default=None, max_length=60)
    type: Literal["text", "number", "currency", "date", "boolean", "select", "url"] | None = None
    options: list[Label] = Field(default_factory=list, max_length=60)
    required: bool = False

    @model_validator(mode="after")
    def _a_list_has_options(self) -> FieldPlanRequest:
        if self.type == "select" and not self.options:
            raise ValueError(f"Escribe al menos una opción para «{self.label}».")
        return self

    def plan(self) -> FieldPlan:
        return FieldPlan(self.label, self.key, self.type, tuple(dict.fromkeys(self.options)), self.required)


class CategoryRequest(BaseModel):
    name: Label
    fields: list[Label] = Field(default_factory=list, max_length=MAX_FIELDS)
    #: With it, the kind has to be new and it is left exactly like this.
    layout: list[FieldPlanRequest] | None = Field(default=None, max_length=2 * MAX_FIELDS)


class LayoutRequest(BaseModel):
    name: Label
    layout: list[FieldPlanRequest] = Field(max_length=2 * MAX_FIELDS)


class FieldRequest(BaseModel):
    label: Label


class DraftDTO(BaseModel):
    """Said, not in the list yet: the app shows it and puts it there."""

    id: UUID
    name: str
    quantity: int
    unit_cost: str | None
    unit_price: str | None
    category_id: UUID | None
    #: The kind of garment, when the shop has no category for it.
    template: str | None
    attributes: dict[str, Any]
    group_id: UUID | None


class NewFieldDTO(BaseModel):
    category_id: UUID
    category: str
    label: str


class HeardDTO(BaseModel):
    kind: Literal["items", "change", "new_field", "none"]
    transcript: str
    items: list[DraftDTO] = []
    new_field: NewFieldDTO | None = None
    doubts: list[str] = []


class SavedDTO(BaseModel):
    units: int


def _money(value: Decimal | None) -> str | None:
    return None if value is None else f"{value:.2f}"


class _View:
    def __init__(self, db: Session, user: AuthenticatedUser) -> None:
        self.db, self.user, self.intake, self.catalog = db, user, Intake(db, user), Catalog(db, user.company_id)

    def item(self, m: IntakeItemModel) -> ItemDTO:
        new = m.product_id is None
        return ItemDTO(
            id=m.id, product_id=m.product_id, barcode=m.barcode, name=m.name, quantity=m.quantity,
            full_name=self.catalog.full_name(m.name, m.attributes) if new else m.name,
            unit_cost=_money(m.unit_cost) if self.user.may("see_costs") else None, unit_price=_money(m.unit_price),
            category_id=m.category_id, attributes=m.attributes, group_id=m.group_id,
            missing=self.catalog.missing(m.category_id, m.attributes) if new else [],
        )

    def whole(self, m: IntakeListModel) -> ListDTO:
        items, author = self.intake.items(m.id), self.db.get(UserModel, m.user_id)
        return ListDTO(
            id=m.id, status=m.status, by=author.full_name if author else "", units=sum(i.quantity for i in items),
            supplier_id=m.supplier_id if self.user.may("see_suppliers") else None, items=[self.item(i) for i in items],
        )

    def fields(self, category_id: UUID | None) -> list[FieldDTO]:
        return [FieldDTO(key=f.key, label=f.label, type=f.field_type, options=f.options, required=f.is_required,
                         everywhere=str(category_id) not in f.category_ids) for f in self.catalog.fields_of(category_id)]

    def category(self, category: Category) -> CategoryDTO:
        assert category.id is not None
        return CategoryDTO(id=category.id, name=category.name, fields=self.fields(category.id))

    def templates(self) -> list[Template]:
        return [t for t in TEMPLATES.values() if self.catalog.named(t.name) is None]

    def all(self) -> IntakeDTO:
        mine = self.intake.mine()
        return IntakeDTO(
            mine=self.whole(mine) if mine else None, waiting=[self.whole(w) for w in self.intake.waiting()],
            categories=[CategoryDTO(id=i, name=c.name, fields=self.fields(i)) for i, c in self.catalog.categories.items()],
            fields=self.fields(None), templates=[TemplateDTO(id=t.id, name=t.name, fields=list(t.fields)) for t in self.templates()],
            can_save=self.user.may("save_stock"), can_see_costs=self.user.may("see_costs"),
            can_see_suppliers=self.user.may("see_suppliers"), can_manage=self.user.manages,
        )


def get_view(db: Session = Depends(get_db, scope="function"), user: AuthenticatedUser = Depends(counter)) -> _View:
    return _View(db, user)


@router.get("", response_model=IntakeDTO)
def see_intake(company_id: UUID, view: _View = Depends(get_view)) -> IntakeDTO:
    return view.all()


@router.post("/scan", response_model=ScanDTO)
def scan_code(company_id: UUID, request: ScanRequest, view: _View = Depends(get_view)) -> ScanDTO:
    """One more of what has that code; `item` is null when it is new."""
    found = view.intake.scan(request.scan_id, request.barcode)
    return ScanDTO(item=view.item(found) if found else None)


@router.put("/items/{item_id}", response_model=ItemDTO)
def put_item(company_id: UUID, item_id: UUID, request: ItemRequest, view: _View = Depends(get_view)) -> ItemDTO:
    values = request.model_dump()
    if not view.user.may("see_costs"):
        del values["unit_cost"]
    return view.item(view.intake.put(item_id, values))


@router.delete("/items/{item_id}", status_code=204)
def remove_item(company_id: UUID, item_id: UUID, view: _View = Depends(get_view)) -> Response:
    view.intake.remove(item_id)
    return Response(status_code=204)


@router.put("/supplier", status_code=204)
def set_supplier(company_id: UUID, request: SupplierRequest, view: _View = Depends(get_view)) -> Response:
    if not view.user.may("see_suppliers"):
        raise ForbiddenError(message="Tu usuario no puede ver los proveedores.")
    view.intake.set_supplier(request.list_id, request.supplier_id)
    return Response(status_code=204)


@router.post("/lists/{list_id}/send", response_model=ListDTO)
def send_list(company_id: UUID, list_id: UUID, view: _View = Depends(get_view)) -> ListDTO:
    return view.whole(view.intake.send(list_id))


@router.post("/lists/{list_id}/save", response_model=SavedDTO)
def save_list(company_id: UUID, list_id: UUID, view: _View = Depends(get_view)) -> SavedDTO:
    if not view.user.may("save_stock"):
        raise ForbiddenError(message="Tu usuario no puede guardar en el inventario. Envía la lista a revisar.")
    return SavedDTO(units=view.intake.save(list_id))


@router.delete("/lists/{list_id}", status_code=204)
def discard_list(company_id: UUID, list_id: UUID, view: _View = Depends(get_view)) -> Response:
    view.intake.discard(list_id)
    return Response(status_code=204)


@router.post("/categories", response_model=CategoryDTO, status_code=201, dependencies=[Depends(manager)])
def add_category(company_id: UUID, request: CategoryRequest, view: _View = Depends(get_view)) -> CategoryDTO:
    """A kind of garment with what it asks for. Repeating it adds only what was missing."""
    if request.layout is not None and (same := view.catalog.named(request.name)):
        raise ConflictError(message=f"Ya tienes un tipo de prenda llamado «{same.name}».")
    category = view.catalog.add_category(request.name, request.fields)
    if request.layout is not None and category.id is not None:
        category = view.catalog.arrange(category.id, request.name, [f.plan() for f in request.layout])
    return view.category(category)


@router.put("/categories/{category_id}", response_model=CategoryDTO, dependencies=[Depends(manager)])
def arrange_category(company_id: UUID, category_id: UUID, request: LayoutRequest, view: _View = Depends(get_view)) -> CategoryDTO:
    """The kind of garment as it has to be: its name, and its fields in order."""
    return view.category(view.catalog.arrange(category_id, request.name, [f.plan() for f in request.layout]))


@router.delete("/categories/{category_id}", status_code=204, dependencies=[Depends(manager)])
def remove_category(company_id: UUID, category_id: UUID, view: _View = Depends(get_view)) -> Response:
    view.catalog.remove_category(category_id)
    return Response(status_code=204)


@router.post("/categories/{category_id}/fields", response_model=CategoryDTO, status_code=201, dependencies=[Depends(manager)])
def add_field(company_id: UUID, category_id: UUID, request: FieldRequest, view: _View = Depends(get_view)) -> CategoryDTO:
    category = view.catalog.categories.get(category_id)
    view.catalog.add_field(UUID(int=0) if category is None else category_id, request.label)
    assert category is not None
    return add_category(company_id, CategoryRequest(name=category.name, fields=[]), view)


@router.post("/dictation", response_model=HeardDTO)
def dictate_items(
    company_id: UUID,
    audio: UploadFile | None = File(None),
    text: str = Form("", max_length=500),
    last_id: UUID | None = Form(None),
    view: _View = Depends(get_view),
    listener: IntakeListener = Depends(get_intake_listener),
) -> HeardDTO:
    """Nothing is stored: the app shows what was understood and puts it in the list."""
    if not audio and not text.strip():
        raise ValidationError(message="Dime qué prenda es.")
    voice = read_voice(audio) if audio else None
    last = view.intake.item(last_id) if last_id else None
    vocabulary = SqlVocabulary(view.db).words(company_id)
    context = IntakeContext(
        categories={
            **{t.name: list(t.fields) for t in view.templates()},
            **{c.name: [f.label + (f" ({' / '.join(f.options)})" if f.options else "") for f in view.catalog.fields_of(i)]
               for i, c in view.catalog.categories.items()},
        },
        brands=vocabulary.to_recognize, text="" if voice else text.strip(),
        last={"name": last.name, "quantity": last.quantity, **last.attributes} if last else None,
    )
    try:
        heard = HeardIntake.model_validate(listener.listen(voice, context))
    except InvalidBody as error:
        raise DictationFailedError(message=NOT_UNDERSTOOD) from error
    return _Drafts(view, vocabulary.fix, last).read(heard)


class _Drafts:
    """From what was heard to what can go in the list."""

    def __init__(self, view: _View, fix: Any, last: IntakeItemModel | None) -> None:
        self._view, self._fix, self._last = view, fix, last
        self._doubts: list[str] = []

    def read(self, heard: HeardIntake) -> HeardDTO:
        said = heard.transcript
        if heard.intent == "new_field":
            category = self._view.catalog.named(heard.field_category)
            if category is None or category.id is None or not heard.field_label or not self._view.user.manages:
                return HeardDTO(kind="none", transcript=said)
            label = heard.field_label[:1].upper() + heard.field_label[1:]
            return HeardDTO(kind="new_field", transcript=said, new_field=NewFieldDTO(category_id=category.id, category=category.name, label=label))
        about_last = heard.intent in ("change", "same")
        if heard.intent == "other" or not heard.items or (about_last and self._last is None and not any(i.name for i in heard.items)):
            return HeardDTO(kind="none", transcript=said)
        if about_last and self._last is not None:
            # One thing is corrected; more than one is always more garments.
            change = heard.intent == "change" and len(heard.items) == 1
            items = [self._from_last(i, self._last, change) for i in heard.items[:MAX_ITEMS]]
            return HeardDTO(kind="change" if change else "items", transcript=said, items=items, doubts=self._doubts)
        items = [d for i in heard.items[:MAX_ITEMS] if (d := self._new(i)).name]
        # The same garment in several sizes or colours.
        if len(items) > 1 and len({plain(d.name) for d in items}) == 1:
            items = [d.model_copy(update={"group_id": items[0].id}) for d in items]
        return HeardDTO(kind="items" if items else "none", transcript=said, items=items, doubts=self._doubts)

    def _values(self, item: HeardItem, category_id: UUID | None, template: Template | None) -> dict[str, Any]:
        said = {slugify(f.field.split(" (")[0]): self._fix(f.value) for f in item.fields if f.field and f.value}
        # «Blanca» and «blanca» are one colour. Brands, sizes and models keep their capitals.
        said = {k: v.lower() if k in DESCRIPTIVE else v for k, v in said.items()}
        if template:
            wanted = {slugify(label) for label in template.fields}
            return {k: v for k, v in said.items() if k in wanted}
        values, doubts = self._view.catalog.typed(said, category_id)
        self._doubts += doubts
        return values

    def _kind(self, item: HeardItem) -> tuple[UUID | None, Template | None]:
        first = item.name.split()[:1]
        for name in (item.category, *first):
            if found := self._view.catalog.named(name):
                return found.id, None
            if template := next((t for t in TEMPLATES.values() if words(name) and words(t.name) == words(name)), None):
                return None, template
        return None, None

    def _costs(self, item: HeardItem) -> str | None:
        return _money(item.each_cost) if self._view.user.may("see_costs") else None

    def _new(self, item: HeardItem) -> DraftDTO:
        category_id, template = self._kind(item)
        name = self._fix(item.name)
        return DraftDTO(
            id=uuid4(), name=name[:1].upper() + name[1:], quantity=item.quantity or 1, unit_cost=self._costs(item),
            unit_price=_money(item.price), category_id=category_id, template=template.id if template else None,
            attributes=self._values(item, category_id, template), group_id=None,
        )

    def _from_last(self, item: HeardItem, last: IntakeItemModel, change: bool) -> DraftDTO:
        see = self._view.user.may("see_costs")
        said = self._values(item, last.category_id, None)
        renamed = self._fix(item.name) if item.name and change else ""
        return DraftDTO(
            id=last.id if change else uuid4(),
            name=renamed or (last.name if change else self._view.catalog.bare_name(last.name, last.attributes)),
            quantity=item.quantity or (last.quantity if change else 1),
            unit_cost=self._costs(item) or (_money(last.unit_cost) if see else None),
            unit_price=_money(item.price) or _money(last.unit_price), category_id=last.category_id, template=None,
            attributes={**last.attributes, **said},
            group_id=last.group_id if change else last.group_id or last.product_id or last.id,
        )
