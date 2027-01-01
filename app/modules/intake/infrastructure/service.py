"""Intake module — counting clothes into a list, and saving it to the inventory all at once."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.companies.infrastructure.persistence.models import CompanyModel
from app.modules.intake.infrastructure.catalog import Catalog
from app.modules.intake.infrastructure.models import IntakeItemModel as Item
from app.modules.intake.infrastructure.models import IntakeListModel as List_
from app.modules.inventory.application.use_cases.arrival import ArrivalLine, ReceiveGoods
from app.modules.inventory.infrastructure.adapters.costing import SqlInboundCosting
from app.modules.inventory.infrastructure.persistence.repositories import SqlInventoryMovementRepository
from app.modules.products.application.use_cases.product import CreateProduct
from app.modules.products.domain.entities import normalize_barcode
from app.modules.products.infrastructure.adapters.custom_attributes import SqlCustomAttributeCaster
from app.modules.products.infrastructure.adapters.stock import SqlProductCodeGenerator
from app.modules.products.infrastructure.persistence.models import ProductModel
from app.modules.products.infrastructure.persistence.repositories import SqlProductRepository
from app.modules.suppliers.infrastructure.persistence.models import SupplierModel
from app.shared.domain.errors import ConflictError, NotFoundError, ValidationError
from app.shared.presentation.deps import AuthenticatedUser

MAX_ITEMS = 500
MAX_QUANTITY = 99_999
OPEN, WAITING, SAVED = "open", "waiting", "saved"


class Intake:
    def __init__(self, session: Session, user: AuthenticatedUser) -> None:
        self._s, self._user, self._company = session, user, user.company_id

    def _lock(self) -> None:
        """Two phones, or a double tap: one after the other."""
        self._s.execute(select(CompanyModel.id).where(CompanyModel.id == self._company).with_for_update())

    # --- lists -------------------------------------------------------------------------------
    def mine(self) -> List_ | None:
        return self._s.execute(select(List_).where(
            List_.company_id == self._company, List_.user_id == self._user.user_id, List_.status == OPEN
        ).order_by(List_.created_at).limit(1)).scalar_one_or_none()

    def waiting(self) -> list[List_]:
        """Somebody who may save sees everyone's; the others, their own."""
        query = select(List_).where(List_.company_id == self._company, List_.status == WAITING).order_by(List_.updated_at)
        if not self._user.may("save_stock"):
            query = query.where(List_.user_id == self._user.user_id)
        return list(self._s.execute(query).scalars())

    def items(self, list_id: UUID) -> list[Item]:
        return list(self._s.execute(select(Item).where(Item.list_id == list_id).order_by(Item.position.desc())).scalars())

    def _open(self) -> List_:
        found = self.mine()
        if found is None:
            found = List_(company_id=self._company, user_id=self._user.user_id, status=OPEN)
            self._s.add(found)
            self._s.flush()
        return found

    def owned(self, list_id: UUID) -> List_:
        found = self._s.get(List_, list_id)
        mine = found is not None and found.company_id == self._company and (
            found.user_id == self._user.user_id or self._user.may("save_stock")
        )
        if found is None or not mine:
            raise NotFoundError(message="Esa lista ya no está.")
        return found

    def _editable(self, list_id: UUID) -> List_:
        found = self.owned(list_id)
        if found.status == SAVED:
            raise ConflictError(message="Esa lista ya se guardó en el inventario.")
        if found.status == WAITING and not self._user.may("save_stock"):
            raise ConflictError(message="Esa lista ya se envió a revisar.")
        return found

    # --- items -------------------------------------------------------------------------------
    def item(self, item_id: UUID) -> Item:
        found = self._s.get(Item, item_id)
        if found is None or found.company_id != self._company:
            raise NotFoundError(message="Esa prenda ya no está en la lista.")
        self.owned(found.list_id)
        return found

    def _by_code(self, list_id: UUID, code: str) -> Item | None:
        return self._s.execute(select(Item).where(Item.list_id == list_id, Item.barcode == code).limit(1)).scalar_one_or_none()

    def product_by_code(self, code: str) -> ProductModel | None:
        """By its barcode, or by bria's own code for what came without one."""
        return self._s.execute(select(ProductModel).where(
            ProductModel.company_id == self._company, (ProductModel.barcode == code) | (ProductModel.sku == code)
        ).order_by((ProductModel.barcode == code).desc()).limit(1)).scalar_one_or_none()

    def _new(self, list_id: UUID, item_id: UUID) -> Item:
        count, last = self._s.execute(select(func.count(), func.max(Item.position)).where(Item.list_id == list_id)).one()
        if count >= MAX_ITEMS:
            raise ValidationError(message=f"La lista ya tiene {MAX_ITEMS} prendas. Guárdala y sigue con otra.")
        item = Item(id=item_id, list_id=list_id, company_id=self._company, position=(last or 0) + 1, attributes={})
        self._s.add(item)
        return item

    def scan(self, scan_id: UUID, raw: str) -> Item | None:
        """One more of it. None when nobody knows that code yet."""
        code = normalize_barcode(raw)
        if code is None:
            raise ValidationError(message="No se leyó el código. Inténtalo otra vez.")
        self._lock()
        mine = self._open()
        item = self._by_code(mine.id, code)
        product = None if item else self.product_by_code(code)
        if item is None and product is not None:
            item = self._s.execute(select(Item).where(
                Item.list_id == mine.id, Item.product_id == product.id
            ).limit(1)).scalar_one_or_none()
        if item is not None:
            if item.last_scan != scan_id:
                item.quantity, item.last_scan = min(item.quantity + 1, MAX_QUANTITY), scan_id
        elif product is not None:
            item = self._new(mine.id, scan_id)
            item.last_scan, item.barcode, item.quantity = scan_id, code, 1
            self._is(item, product)
        self._s.flush()
        return item

    @staticmethod
    def _is(item: Item, product: ProductModel) -> None:
        item.product_id, item.name, item.category_id = product.id, product.name[:200], product.category_id
        item.attributes, item.group_id = dict(product.custom_attributes or {}), product.variant_group
        item.unit_price = product.unit_price or None

    def put(self, item_id: UUID, values: dict[str, Any]) -> Item:
        """Adds it or changes it. A cost arrives only from somebody who may see them."""
        self._lock()
        item = self._s.get(Item, item_id)
        if item is not None:
            if item.company_id != self._company:
                raise NotFoundError(message="Esa prenda ya no está en la lista.")
            home = self._editable(item.list_id)
        else:
            home = self._open()
            item = self._new(home.id, item_id)
        code = normalize_barcode(values.pop("barcode", None))
        if code and code != item.barcode:
            twin = self._by_code(home.id, code)
            if twin is not None and twin.id != item_id:
                raise ConflictError(message=f"Ese código ya está en la lista: «{twin.name}».")
            if item.product_id is None and (product := self.product_by_code(code)) is not None:
                raise ConflictError(message=f"Ese código ya es de «{product.name}». Escanéalo para sumarlo.")
        if values.get("category_id") and values["category_id"] not in Catalog(self._s, self._company).categories:
            raise NotFoundError(message="Esa categoría ya no existe.")
        item.barcode = code
        if item.product_id is not None:  # what the shop already has is not rewritten from here
            values = {k: v for k, v in values.items() if k in ("quantity", "unit_cost")}
        for key, value in values.items():
            setattr(item, key, value)
        self._s.flush()
        return item

    def remove(self, item_id: UUID) -> None:
        item = self.item(item_id)
        self._editable(item.list_id)
        self._s.delete(item)
        self._s.flush()

    # --- the whole list ----------------------------------------------------------------------
    def set_supplier(self, list_id: UUID | None, supplier_id: UUID | None) -> None:
        home = self._editable(list_id) if list_id else self._open()
        if supplier_id is not None:
            supplier = self._s.get(SupplierModel, supplier_id)
            if supplier is None or supplier.company_id != self._company:
                raise NotFoundError(message="Ese proveedor ya no existe.")
        home.supplier_id = supplier_id
        self._s.flush()

    def discard(self, list_id: UUID) -> None:
        home = self._editable(list_id)
        for item in self.items(home.id):
            self._s.delete(item)
        self._s.flush()
        self._s.delete(home)
        self._s.flush()

    def send(self, list_id: UUID) -> List_:
        """To somebody who may save it."""
        self._lock()
        home = self.owned(list_id)
        if home.status == OPEN:
            self._ready(home)
            home.status = WAITING
            self._s.flush()
        return home

    def _ready(self, home: List_) -> tuple[Catalog, list[Item]]:
        items, catalog = self.items(home.id)[::-1], Catalog(self._s, self._company)
        if not items:
            raise ValidationError(message="La lista está vacía.")
        for item in items:
            if item.product_id is None and not item.name.strip():
                raise ValidationError(message="Hay una prenda sin nombre. Complétala o quítala.")
            if item.product_id is None and (missing := catalog.missing(item.category_id, item.attributes)):
                raise ValidationError(message=f"A «{item.name}» le falta: {', '.join(missing)}.")
        return catalog, items

    def save(self, list_id: UUID) -> int:
        """All or nothing, and only once. Returns how many garments came in."""
        self._lock()
        home = self.owned(list_id)
        if home.status == SAVED:
            return sum(i.quantity for i in self.items(home.id))
        catalog, items = self._ready(home)
        products, movements = SqlProductRepository(self._s), SqlInventoryMovementRepository(self._s)
        create = CreateProduct(products, SqlProductCodeGenerator(self._s), None, SqlCustomAttributeCaster(self._s))
        groups = Counter(i.group_id or i.id for i in items)
        lines = []
        for item in items:
            known = self._s.get(ProductModel, item.product_id) if item.product_id else None
            if known is None and item.barcode:
                known = self.product_by_code(item.barcode)  # somebody created it meanwhile
            if known is None:
                made = create.execute(
                    self._company, sku=None, name=catalog.full_name(item.name, item.attributes), unit_cost=Decimal("0"),
                    unit_price=item.unit_price or Decimal("0"), category_id=item.category_id, barcode=item.barcode,
                    custom_attributes=item.attributes,
                )
                known = self._s.get(ProductModel, made.id)
                assert known is not None
            known.is_active = True
            group = item.group_id or item.id
            if item.group_id and (source := self._s.get(ProductModel, group)) and source.company_id == self._company:
                source.variant_group = group  # copied from one the shop already had
            if known.variant_group is None and (groups[group] > 1 or item.group_id):
                known.variant_group = group
            item.product_id = known.id
            lines.append(ArrivalLine(item.quantity, known.id, item.unit_cost))
        self._s.flush()

        def never(*_: object) -> UUID:
            raise AssertionError("every product exists by now")

        ReceiveGoods(products, movements, never, SqlInboundCosting(self._s)).execute(self._company, home.id, lines)
        home.status, home.saved_by, home.saved_at = SAVED, self._user.user_id, datetime.now(timezone.utc)
        self._s.flush()
        return sum(i.quantity for i in items)
