"""What issuing does to the rest of the shop: sales history (what the forecast learns from) and stock.

Only for real comprobantes and only for lines that carry a product of the inventory. It writes the
same rows as the till, so every screen reads them the same way.
"""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.modules.emission.application.products import ShopProduct
from app.modules.emission.domain.entities import ElectronicDocument
from app.modules.emission.domain.enums import Environment
from app.modules.emission.infrastructure.sunat.ubl import LIMA
from app.modules.inventory.infrastructure.persistence.models import InventoryMovementModel as Movement
from app.modules.inventory.infrastructure.persistence.queries import stock_on_hand, stock_on_hand_map
from app.modules.products.infrastructure.persistence.models import CategoryModel, ProductModel
from app.modules.sales.infrastructure.persistence.models import SaleModel, SalesOrderModel
from app.modules.sales.domain.enums import OrderStatus

SALE, SALE_VOID = "sale", "sale_void"  # the till's own


class SqlShop:
    def __init__(self, session: Session) -> None:
        self._s = session

    def catalog(self, company_id: UUID) -> list[ShopProduct]:
        stock = stock_on_hand_map(self._s, company_id)
        rows = self._s.execute(
            select(
                ProductModel.id, ProductModel.name, ProductModel.unit_price, ProductModel.sku, ProductModel.barcode,
                ProductModel.custom_attributes, CategoryModel.name.label("category"),
            ).outerjoin(CategoryModel, CategoryModel.id == ProductModel.category_id)
            .where(ProductModel.company_id == company_id, ProductModel.is_active.is_(True)).order_by(ProductModel.name)
        ).all()
        return [
            ShopProduct(r.id, r.name, r.unit_price, stock.get(r.id, 0), " ".join(
                str(x) for x in (r.name, r.sku, r.barcode or "", r.category or "", *(r.custom_attributes or {}).values()) if x
            )) for r in rows
        ]

    def sell(self, document: ElectronicDocument) -> None:
        if document.sale:  # the till already took it out of stock; here it only learns its comprobante
            self._s.execute(update(SalesOrderModel).where(
                SalesOrderModel.company_id == document.company_id, SalesOrderModel.id == document.sale.order_id
            ).values(
                comprobante_id=document.id, document_type=document.document_type.value, subtotal=document.subtotal, igv=document.igv,
                client_doc_type=document.client_doc_type.value, client_doc_number=document.client_doc_number,
                client_name=document.client_name, client_address=document.client_address,
            ))
            return
        lines = [(x.product_id, x) for x in document.lines if x.product_id]
        if document.environment != Environment.PRODUCTION or not lines:
            return
        products = {p.id: p for p in self._s.execute(select(ProductModel).where(
            ProductModel.company_id == document.company_id, ProductModel.id.in_([pid for pid, _ in lines])
        )).scalars()}
        left = {pid: max(stock_on_hand(self._s, document.company_id, pid), 0) for pid in products}
        for pid, line in lines:
            product = products.get(pid)
            if product is None:
                continue
            units = int(line.quantity)
            self._s.add(SaleModel(
                company_id=document.company_id, product_id=pid, order_id=document.id,
                sale_date=document.issued_at.astimezone(LIMA).date(), quantity=units, unit_price=line.unit_price,
                total_amount=line.total, currency=product.currency, unit_cost=product.unit_cost,
            ))
            # The garment is already in the customer's hands: a count that was short never stops
            # the sale, and never goes below zero.
            out = min(units, left[pid])
            left[pid] -= out
            if out:
                self._s.add(Movement(
                    company_id=document.company_id, product_id=pid, movement_type="outbound", quantity=out,
                    reason=f"{document.document_type.value.capitalize()} {document.number}", occurred_at=document.issued_at,
                    unit_cost=product.unit_cost, reference_type=SALE, reference_id=document.id,
                ))
        self._s.flush()

    def undo(self, company_id: UUID, document_id: UUID, reason: str) -> None:
        order = self._s.execute(select(SalesOrderModel).where(
            SalesOrderModel.company_id == company_id, SalesOrderModel.comprobante_id == document_id
        )).scalar_one_or_none()
        if order is None:
            self._s.execute(delete(SaleModel).where(SaleModel.company_id == company_id, SaleModel.order_id == document_id))
        else:
            document_id = order.id
            order.status = OrderStatus.VOIDED.value
            order.notes = f"{order.notes} · {reason}".strip(" ·")[:500]
        moved = list(self._s.execute(select(Movement).where(
            Movement.company_id == company_id, Movement.reference_id == document_id, Movement.reference_type.in_((SALE, SALE_VOID))
        )).scalars())
        if any(m.reference_type == SALE_VOID for m in moved):
            return  # already given back
        for m in moved:
            self._s.add(Movement(
                company_id=company_id, product_id=m.product_id, movement_type="inbound", quantity=m.quantity, reason=reason[:255],
                occurred_at=datetime.now(timezone.utc), unit_cost=m.unit_cost, reference_type=SALE_VOID, reference_id=document_id,
            ))
        self._s.flush()
