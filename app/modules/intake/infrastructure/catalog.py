"""Intake module — the shop's categories and the fields each one asks for."""
from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.modules.custom_fields.domain.entities import CustomFieldDefinition, slugify
from app.modules.custom_fields.domain.values import coerce_value
from app.modules.custom_fields.infrastructure.persistence.repositories import SqlCustomFieldRepository
from app.modules.intake.domain.templates import BRAND, COLOR, SIZE
from app.modules.products.domain.entities import Category
from app.modules.products.infrastructure.persistence.repositories import SqlCategoryRepository
from app.modules.vocabulary.domain.words import plain
from app.shared.domain.errors import NotFoundError, ValidationError
from app.shared.domain.text_search import words

MAX_FIELDS = 15


class Catalog:
    """Read once per request."""

    def __init__(self, session: Session, company_id: UUID) -> None:
        self._categories, self._fields = SqlCategoryRepository(session), SqlCustomFieldRepository(session)
        self._company = company_id
        self._load()

    def _load(self) -> None:
        self.categories = {c.id: c for c in self._categories.list_by_company(self._company) if c.id}
        self.fields = self._fields.list(self._company, "product")

    def scope(self, category_id: UUID | None) -> set[str]:
        """The category and the ones above it."""
        found: set[str] = set()
        while category_id and category_id in self.categories and str(category_id) not in found:
            found.add(str(category_id))
            category_id = self.categories[category_id].parent_id
        return found

    def fields_of(self, category_id: UUID | None) -> list[CustomFieldDefinition]:
        scope = self.scope(category_id)
        return [f for f in self.fields if f.is_visible and (not f.category_ids or scope & set(f.category_ids))]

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
        field = self._fields.get_by_key(self._company, "product", slugify(label))
        own = str(category_id)
        if field is None:
            self._fields.add(CustomFieldDefinition(
                company_id=self._company, entity="product", label=label, category_ids=[own],
                position=self._fields.next_position(self._company, "product"),
            ))
        elif field.category_ids and own not in field.category_ids:
            field.category_ids = [*field.category_ids, own]
            self._fields.update(field)
