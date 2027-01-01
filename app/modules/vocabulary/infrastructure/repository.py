"""Vocabulary module — a shop's words, from its inventory and from what it taught."""
from __future__ import annotations

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.companies.infrastructure.persistence.models import CompanyModel
from app.modules.custom_fields.infrastructure.persistence.models import CustomFieldDefinitionModel as Field
from app.modules.products.infrastructure.persistence.models import ProductModel
from app.modules.vocabulary.domain.words import Words, lesson, plain
from app.modules.vocabulary.infrastructure.models import ShopWordModel as Model
from app.shared.domain.errors import NotFoundError, ValidationError

MAX_WORDS = 500


class SqlVocabulary:
    def __init__(self, session: Session) -> None:
        self._s = session

    def taught(self, company_id: UUID) -> list[Model]:
        return list(self._s.execute(select(Model).where(Model.company_id == company_id).order_by(Model.meant, Model.heard)).scalars())

    def brands_in_stock(self, company_id: UUID) -> list[str]:
        """The values of the shop's own column «Marca», most used first."""
        keys = [k for k, label in self._s.execute(select(Field.key, Field.label).where(
            Field.company_id == company_id, Field.entity == "product"
        )).all() if plain(label).split()[:1] in (["marca"], ["marcas"])]
        if not keys:
            return []
        seen: dict[str, int] = {}
        for own in self._s.execute(select(ProductModel.custom_attributes).where(
            ProductModel.company_id == company_id, ProductModel.is_active.is_(True)
        )).scalars():
            for key in keys:
                value = (own or {}).get(key)
                for brand in value if isinstance(value, list) else [value]:
                    if isinstance(brand, str) and brand.strip():
                        seen[brand.strip()[:80]] = seen.get(brand.strip()[:80], 0) + 1
        return sorted(seen, key=lambda b: (-seen[b], b))

    def words(self, company_id: UUID) -> Words:
        taught = self.taught(company_id)
        names = self._s.execute(
            select(ProductModel.name).where(ProductModel.company_id == company_id, ProductModel.is_active.is_(True))
        ).scalars().all()
        return Words(
            [*(t.meant for t in taught if t.heard == plain(t.meant)), *self.brands_in_stock(company_id)],
            {t.heard: t.meant for t in taught}, names,
        )

    def teach(self, company_id: UUID, heard: str, meant: str) -> Model:
        """What was taught last wins. Without anything heard, it is just a word the shop uses."""
        meant = meant.strip()[:80].strip()
        key = plain(heard or meant)[:80].strip()
        if not key or not plain(meant):
            raise ValidationError(message="Escribe la palabra tal como quieres que salga.")
        # Two phones teaching the same at once: the second one waits.
        self._s.execute(select(CompanyModel.id).where(CompanyModel.id == company_id).with_for_update())
        model = self._s.execute(select(Model).where(Model.company_id == company_id, Model.heard == key)).scalar_one_or_none()
        if model is None:
            count = self._s.execute(select(func.count()).select_from(Model).where(Model.company_id == company_id)).scalar_one()
            if count >= MAX_WORDS:
                raise ValidationError(message=f"Ya tienes {MAX_WORDS} palabras. Borra las que no uses.")
            model = Model(company_id=company_id, heard=key)
            self._s.add(model)
        model.meant = meant
        self._s.flush()
        return model

    def learn(self, company_id: UUID, heard: str, final: str) -> Model | None:
        """From a correction made by hand; None when it teaches nothing."""
        found = lesson(heard, final)
        return self.teach(company_id, *found) if found else None

    def forget(self, company_id: UUID, word_id: UUID) -> None:
        model = self._s.get(Model, word_id)
        if model is None or model.company_id != company_id:
            raise NotFoundError(message="Esa palabra ya no está.")
        self._s.delete(model)
        self._s.flush()
