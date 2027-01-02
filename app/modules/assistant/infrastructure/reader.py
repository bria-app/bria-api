"""Reads the shop's records for the assistant. Only SELECTs, always for one company."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, defer

from app.modules.assistant.application.answers import (
    LineSold,
    ProductSold,
    ProductStock,
    Purchase,
    Sold,
    Waiting,
    amount,
)
from app.modules.custom_fields.infrastructure.persistence.models import CustomFieldDefinitionModel
from app.modules.emission.domain.enums import EmissionStatus, Environment
from app.modules.emission.infrastructure.persistence.models import ElectronicDocumentModel as Doc
from app.modules.emission.infrastructure.sunat.ubl import LIMA
from app.modules.inventory.infrastructure.persistence.queries import stock_on_hand_map
from app.modules.invoicing.domain.enums import DocumentType
from app.modules.products.infrastructure.persistence.models import CategoryModel, ProductModel
from app.modules.recommendations.domain.enums import RecommendationStatus
from app.modules.recommendations.infrastructure.persistence.models import RecommendationModel
from app.modules.sales.domain.enums import OrderStatus
from app.modules.sales.infrastructure.persistence.models import SaleModel, SalesOrderModel
from app.shared.domain.text_search import words

ZERO = Decimal("0")
MAX_PURCHASES = 3000
KNOWN_NAMES = 60


class SqlShopReader:
    def __init__(self, session: Session, environment: Environment) -> None:
        self._s = session
        self._environment = environment
        self.test_mode = environment == Environment.BETA
        self._found: dict[UUID, ProductStock] | None = None

    def _catalog(self, company_id: UUID) -> dict[UUID, ProductStock]:
        """Every product, also inactive ones (they may have been sold), read once per question."""
        if self._found is None:
            labels = {key: label for key, label in self._s.execute(
                select(CustomFieldDefinitionModel.key, CustomFieldDefinitionModel.label).where(
                    CustomFieldDefinitionModel.company_id == company_id, CustomFieldDefinitionModel.entity == "product"
                )
            ).all()}
            self._found = {}
            for p, category in self._s.execute(
                select(ProductModel, CategoryModel.name).outerjoin(CategoryModel, CategoryModel.id == ProductModel.category_id)
                .options(defer(ProductModel.image_url)).where(ProductModel.company_id == company_id)
            ).all():
                own = tuple(
                    (labels[key], ", ".join(map(str, value)) if isinstance(value, list) else str(value))
                    for key, value in (p.custom_attributes or {}).items()
                    if key in labels and value not in (None, "", []) and not isinstance(value, (bool, dict))
                )
                details = ((("Categoría", category),) if category else ()) + own
                self._found[p.id] = ProductStock(
                    p.name, 0, p.unit_price, p.safety_stock, description=p.description.strip(), details=details,
                    text=" ".join((p.name, p.description, p.sku, p.barcode or "", *(f"{k} {v}" for k, v in details))),
                    id=p.id,
                )
        return self._found

    def known_names(self, company_id: UUID) -> list[str]:
        recent = self._s.execute(
            select(Doc.lines).where(self.emitted(company_id)).order_by(Doc.issued_at.desc()).limit(40)
        ).scalars()
        names = [line["description"] for lines in recent for line in lines] + [p.name for p in self._catalog(company_id).values()]
        return list(dict.fromkeys(names))[:KNOWN_NAMES]

    def lines_sold(self, company_id: UUID) -> list[LineSold]:
        catalog = self._catalog(company_id)
        till = self._s.execute(
            select(SaleModel.product_id, SaleModel.sale_date, SaleModel.quantity, SaleModel.unit_price)
            .outerjoin(SalesOrderModel, SalesOrderModel.id == SaleModel.order_id)
            .where(self._till(company_id, date.min, date.max)).order_by(SaleModel.sale_date.desc()).limit(MAX_PURCHASES)
        ).all()
        found = [
            LineSold(catalog[x.product_id].name, x.sale_date, Decimal(x.quantity), x.unit_price, False, catalog[x.product_id].text)
            for x in till if x.product_id in catalog
        ]
        for issued_at, lines in self._s.execute(
            select(Doc.issued_at, Doc.lines).where(self.emitted(company_id)).order_by(Doc.issued_at.desc()).limit(MAX_PURCHASES)
        ).all():
            day = issued_at.astimezone(LIMA).date()
            found += [LineSold(x["description"], day, Decimal(x["quantity"]), Decimal(x["unit_price"]), True, x["description"]) for x in lines]
        return sorted(found, key=lambda x: x.day, reverse=True)

    def emitted(self, company_id: UUID) -> Any:
        """Sales made in «Emitir». The comprobantes of the till are not here: their sale already counts."""
        return and_(self.standing(company_id), Doc.id.not_in(
            select(SalesOrderModel.comprobante_id).where(SalesOrderModel.company_id == company_id, SalesOrderModel.comprobante_id.is_not(None))
        ))

    def standing(self, company_id: UUID) -> Any:
        """Comprobantes that are valid: neither notes, nor rejected, nor undone by a note."""
        undone = select(Doc.corrects_id).where(
            Doc.company_id == company_id, Doc.corrects_id.is_not(None), Doc.status != EmissionStatus.RECHAZADO.value
        )
        return and_(
            Doc.company_id == company_id, Doc.environment == self._environment.value, Doc.corrects_id.is_(None),
            Doc.status != EmissionStatus.RECHAZADO.value, Doc.id.not_in(undone),
        )

    @staticmethod
    def between(start: date, end: date) -> Any:
        first = datetime.combine(start, time.min, LIMA)
        return and_(Doc.issued_at >= first, Doc.issued_at < datetime.combine(end + timedelta(days=1), time.min, LIMA))

    @staticmethod
    def _till(company_id: UUID, start: date, end: date) -> Any:
        return and_(
            SaleModel.company_id == company_id, SaleModel.sale_date >= start, SaleModel.sale_date <= end,
            or_(SalesOrderModel.id.is_(None), SalesOrderModel.status != OrderStatus.VOIDED.value),
            # What «Emitir» sold from the inventory is counted with its comprobante, not twice.
            or_(SaleModel.order_id.is_(None), SaleModel.order_id.not_in(select(Doc.id).where(Doc.company_id == company_id))),
        )

    def sold(self, company_id: UUID, start: date, end: date) -> Sold:
        issued = {kind: int(n) for kind, n in self._s.execute(
            select(Doc.document_type, func.count()).where(self.standing(company_id), self.between(start, end)).group_by(Doc.document_type)
        ).all()}
        alone, emitted = self._s.execute(
            select(func.count(), func.coalesce(func.sum(Doc.total), 0)).where(self.emitted(company_id), self.between(start, end))
        ).one()
        till, tickets = self._s.execute(
            select(func.coalesce(func.sum(SaleModel.total_amount), 0), func.count(SaleModel.order_id.distinct()))
            .outerjoin(SalesOrderModel, SalesOrderModel.id == SaleModel.order_id).where(self._till(company_id, start, end))
        ).one()
        return Sold(
            till=Decimal(till), till_count=int(tickets),
            boletas=issued.get(DocumentType.BOLETA.value, 0), facturas=issued.get(DocumentType.FACTURA.value, 0),
            emitted=Decimal(emitted), emitted_count=int(alone),
        )

    def products_sold(self, company_id: UUID, start: date, end: date) -> list[ProductSold]:
        found: dict[tuple[str, ...], ProductSold] = {}

        def add(name: str, units: Decimal, total: Decimal, text: str) -> None:
            key = tuple(sorted(words(name)))
            before = found.get(key, ProductSold(name, ZERO, ZERO))
            found[key] = ProductSold(before.name, before.units + units, before.amount + total, f"{before.text} {text}")

        for pid, name, sold, total in self._s.execute(
            select(ProductModel.id, ProductModel.name, func.sum(SaleModel.quantity), func.sum(SaleModel.total_amount))
            .join(ProductModel, ProductModel.id == SaleModel.product_id)
            .outerjoin(SalesOrderModel, SalesOrderModel.id == SaleModel.order_id)
            .where(self._till(company_id, start, end)).group_by(ProductModel.id, ProductModel.name)
        ).all():
            add(name, Decimal(sold), Decimal(total), self._catalog(company_id)[pid].text)
        for lines in self._s.execute(
            select(Doc.lines).where(self.emitted(company_id), self.between(start, end)).order_by(Doc.issued_at)
        ).scalars():
            for line in lines:
                quantity = Decimal(line["quantity"])
                add(line["description"], quantity, quantity * Decimal(line["unit_price"]), line["description"])
        return sorted(found.values(), key=lambda p: (-p.units, -p.amount))

    def purchases(self, company_id: UUID) -> list[Purchase]:
        docs = self._s.execute(
            select(Doc.client_name, Doc.issued_at, Doc.series, Doc.correlativo, Doc.lines, Doc.total)
            .where(self.emitted(company_id), Doc.client_name != "").order_by(Doc.issued_at.desc()).limit(MAX_PURCHASES)
        ).all()
        orders = self._s.execute(
            select(SalesOrderModel.client_name, SalesOrderModel.sold_at, SalesOrderModel.order_number, SalesOrderModel.total)
            .where(
                SalesOrderModel.company_id == company_id, SalesOrderModel.client_name != "",
                SalesOrderModel.status != OrderStatus.VOIDED.value,
            ).order_by(SalesOrderModel.sold_at.desc()).limit(MAX_PURCHASES)
        ).all()
        found = [(d.issued_at, Purchase(
            d.client_name, d.issued_at.astimezone(LIMA).date(), f"{d.series}-{d.correlativo}",
            ", ".join(f"{amount(Decimal(x['quantity']))} {x['description']}" for x in d.lines[:3]) + (" y más" if len(d.lines) > 3 else ""),
            d.total,
        )) for d in docs]
        found += [(o.sold_at, Purchase(
            o.client_name, o.sold_at.astimezone(LIMA).date(), str(o.order_number), "en caja", o.total
        )) for o in orders]
        return [p for _, p in sorted(found, key=lambda x: x[0], reverse=True)]

    def stock(self, company_id: UUID) -> list[ProductStock]:
        on_hand = stock_on_hand_map(self._s, company_id)
        suggested: dict[UUID, int] = {pid: quantity for pid, quantity in self._s.execute(
            select(RecommendationModel.product_id, RecommendationModel.recommended_quantity).where(
                RecommendationModel.company_id == company_id, RecommendationModel.status == RecommendationStatus.PENDING.value
            ).order_by(RecommendationModel.created_at)
        ).all()}
        active = self._s.execute(
            select(ProductModel.id).where(ProductModel.company_id == company_id, ProductModel.is_active.is_(True)).order_by(ProductModel.name)
        ).scalars()
        catalog = self._catalog(company_id)
        return [replace(catalog[pid], on_hand=on_hand.get(pid, 0), suggested=suggested.get(pid, 0)) for pid in active]

    def waiting(self, company_id: UUID) -> list[Waiting]:
        rows = self._s.execute(
            select(Doc.series, Doc.correlativo, Doc.total).where(
                Doc.company_id == company_id, Doc.environment == self._environment.value,
                Doc.status == EmissionStatus.PENDIENTE.value,
            ).order_by(Doc.issued_at)
        ).all()
        return [Waiting(f"{r.series}-{r.correlativo}", r.total) for r in rows]
