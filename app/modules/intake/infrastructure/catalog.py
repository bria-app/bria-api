"""Intake module — the shop's categories and the fields each one asks for."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.modules.custom_fields.application.use_cases import UpdateCustomField
from app.modules.custom_fields.domain.entities import CustomFieldDefinition, slugify
from app.modules.custom_fields.domain.values import coerce_value
from app.modules.custom_fields.infrastructure.persistence.repositories import SqlCustomFieldRepository, SqlUiPreferenceRepository
from app.modules.intake.domain.templates import BRAND, COLOR, SIZE
from app.modules.intake.infrastructure.models import IntakeItemModel
from app.modules.products.application.use_cases.category import DeleteCategory
from app.modules.products.domain.entities import Category
from app.modules.products.infrastructure.persistence.repositories import SqlCategoryRepository
from app.modules.vocabulary.domain.words import plain
from app.shared.domain.errors import ConflictError, NotFoundError, ValidationError
from app.shared.domain.text_search import words

MAX_FIELDS = 15
#: {category: [keys]}. Each kind of garment has its own order, though it shares fields with others.
ORDER = "intake_field_order"


@dataclass(frozen=True)
class FieldPlan:
    """A field as the administrator left it. Without `key` it is new, or one of another kind of garment."""

    label: str
    key: str | None = None
    #: None: whichever it already is, or text.
    type: str | None = None
    options: tuple[str, ...] = ()
    required: bool = False


class Catalog:
    """Read once per request."""

    def __init__(self, session: Session, company_id: UUID) -> None:
        self._categories, self._fields = SqlCategoryRepository(session), SqlCustomFieldRepository(session)
        self._company, self._session, self._preferences = company_id, session, SqlUiPreferenceRepository(session)
        self._load()

    def _load(self) -> None:
        self.categories = {c.id: c for c in self._categories.list_by_company(self._company) if c.id}
        self.fields = self._fields.list(self._company, "product")
        kept = self._preferences.get(self._company, ORDER)
        self._order: dict[str, list[str]] = {
            c: keys for c, keys in (kept.items() if isinstance(kept, dict) else ()) if isinstance(keys, list)
        }

    def _save_order(self) -> None:
        alive = {str(i) for i in self.categories}
        self._preferences.put(self._company, ORDER, {c: keys for c, keys in self._order.items() if c in alive})

    def scope(self, category_id: UUID | None) -> set[str]:
        """The category and the ones above it."""
        found: set[str] = set()
        while category_id and category_id in self.categories and str(category_id) not in found:
            found.add(str(category_id))
            category_id = self.categories[category_id].parent_id
        return found

    def fields_of(self, category_id: UUID | None) -> list[CustomFieldDefinition]:
        scope = self.scope(category_id)
        order = self._order.get(str(category_id), [])
        mine = [f for f in self.fields if f.is_visible and (not f.category_ids or scope & set(f.category_ids))]
        return sorted(mine, key=lambda f: order.index(f.key) if f.key in order else len(order))

    def named(self, name: str) -> Category | None:
        """«blusas» and «Blusa» are the same one."""
        wanted = words(name)
        return next((c for c in self.categories.values() if wanted and words(c.name) == wanted), None)

    def missing(self, category_id: UUID | None, attributes: dict[str, Any]) -> list[str]:
        return [f.label for f in self.fields_of(category_id) if f.is_required and attributes.get(f.key) in (None, "")]

    def full_name(self, name: str, attributes: dict[str, Any]) -> str:
        """With its brand, colour and size, so two sizes are told apart when selling."""
        out = name.strip()
        for label, before in ((BRAND, ""), (COLOR, ""), (SIZE, "talla ")):
            value = str(attributes.get(slugify(label)) or "").strip()
            if value and not set(plain(value).split()) <= set(plain(out).split()):
                out += f" {before}{value}"
        return out[:255]

    def bare_name(self, name: str, attributes: dict[str, Any]) -> str:
        """`full_name` without size and colour, to copy a garment in another size."""
        out = name.strip()
        for label, before in ((SIZE, "talla "), (COLOR, "")):
            tail = f" {before}{str(attributes.get(slugify(label)) or '').strip()}"
            if tail.strip() != before.strip() and plain(out).endswith(" " + plain(tail)):
                out = out[: len(out) - len(tail)].strip() or out
        return out

    def typed(self, heard: dict[str, str], category_id: UUID | None) -> tuple[dict[str, Any], list[str]]:
        """The values as each field keeps them, and what did not fit."""
        fields, out, doubts = {f.key: f for f in self.fields_of(category_id)}, {}, []
        for key, raw in heard.items():
            if (f := fields.get(key)) is None:
                continue
            try:
                out[key] = coerce_value(f.field_type, raw, label=f.label, options=f.options)
            except ValidationError as error:
                doubts.append(error.message)
        return out, doubts

    def add_category(self, name: str, labels: list[str]) -> Category:
        category = self.named(name) or self._categories.add(Category(company_id=self._company, name=name.strip()))
        assert category.id is not None
        for label in labels:
            self.add_field(category.id, label)
        self._load()
        return category

    def add_field(self, category_id: UUID, label: str) -> None:
        """A field the shop already has is shared, not repeated: «Talla» is one for everything."""
        if category_id not in self.categories and self._categories.get_by_id(category_id) is None:
            raise NotFoundError(message="Esa categoría ya no existe.")
        self.fields = self._fields.list(self._company, "product")
        self._place(category_id, FieldPlan(label=label))

    def arrange(self, category_id: UUID, name: str, plans: list[FieldPlan]) -> Category:
        """Leaves the kind of garment exactly like this: name, fields and their order.

        What is taken out stops being asked; what was already written in the garments stays. A field
        of every garment (`everywhere`) is not taken out from here: leaving it out changes nothing.
        """
        category = self.categories.get(category_id)
        if category is None:
            raise NotFoundError(message="Ese tipo de prenda ya no existe.")
        same = self.named(name)
        if same is not None and same.id != category_id:
            raise ConflictError(message=f"Ya tienes un tipo de prenda llamado «{same.name}».")
        labels = [slugify(p.label) for p in plans]
        if len(set(labels)) != len(labels):
            raise ValidationError(message="Hay dos datos con el mismo nombre. Cambia uno.")
        if category.name != name:
            category.name = name
            self._categories.update(category)
        kept = [self._place(category_id, p) for p in plans]
        self._release(category_id, set(kept))
        self._order[str(category_id)] = [f.key for i in kept if (f := self._fields.get(i))]
        self._save_order()
        self._load()
        return category

    def remove_category(self, category_id: UUID) -> None:
        """Only an empty one: with garments in it, `DeleteCategory` says so."""
        DeleteCategory(self._categories).execute(self._company, category_id)
        self._session.execute(update(IntakeItemModel).where(
            IntakeItemModel.company_id == self._company, IntakeItemModel.category_id == category_id,
        ).values(category_id=None))
        self._release(category_id, set())
        self._load()

    def _release(self, category_id: UUID, keep: set[UUID]) -> None:
        own, alive = str(category_id), {str(i) for i in self.categories}
        for f in self._fields.list(self._company, "product"):
            if own not in f.category_ids or f.id in keep:
                continue
            others = [c for c in f.category_ids if c != own and c in alive]
            if others:
                f.category_ids = others
            else:
                f.is_visible = False  # with no categories left it would be asked of every garment
            self._fields.update(f)

    def _place(self, category_id: UUID, plan: FieldPlan) -> UUID:
        """Puts the field in the category, creating it only if the shop does not have it."""
        slug = slugify(plan.label)
        alike = sorted((f for f in self.fields if slugify(f.label) == slug), key=lambda f: not f.is_visible)
        changes: dict[str, Any] = {}
        if plan.key is not None:
            field = next((f for f in self.fields if f.key == plan.key), None)
            if field is None:
                raise NotFoundError(message=f"El dato «{plan.label}» ya no existe. Vuelve a abrir el tipo de prenda.")
            if any(f.is_visible and f.key != field.key for f in alike):
                raise ConflictError(message=f"Ya tienes otro dato llamado «{plan.label}». Usa ese o cambia el nombre.")
            changes = {"label": plan.label, "is_required": plan.required}
            # «Talla» may become a list to choose from, or stop being one: what is written stays as it is.
            if {plan.type, field.field_type} == {"text", "select"}:
                field.field_type, field.rules = plan.type or "text", {}
                field.options = list(plan.options) if plan.type == "select" else []
                self._fields.update(field)
        else:
            field = next((f for f in alike if f.is_visible or plan.type in (None, f.field_type)), None)
            if field is not None and plan.type not in (None, field.field_type):
                raise ConflictError(message=f"Ya tienes un dato llamado «{field.label}» de otra clase. Usa ese o cambia el nombre.")
            if field is not None and not field.is_visible:
                changes = {"is_required": plan.required}
        if field is None:
            taken, key, n = {f.key for f in self.fields}, slug, 2
            while key in taken:
                key, n = f"{slug[:56]}_{n}", n + 1
            field = self._fields.add(CustomFieldDefinition(
                company_id=self._company, entity="product", label=plan.label, key=key, field_type=plan.type or "text",
                options=list(plan.options), is_required=plan.required, category_ids=[str(category_id)],
                position=self._fields.next_position(self._company, "product"),
            ))
            self.fields.append(field)
        else:
            if field.field_type == "select" and plan.options and (plan.key or changes):
                changes["options"] = list(plan.options)
            if not field.is_visible:
                changes |= {"is_visible": True, "category_ids": [str(category_id)]}
            elif field.category_ids and not self.scope(category_id) & set(field.category_ids):
                changes["category_ids"] = [*field.category_ids, str(category_id)]
            if changes:
                assert field.id is not None
                UpdateCustomField(self._fields).execute(self._company, field.id, **changes)
        assert field.id is not None
        return field.id
