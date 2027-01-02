"""Sales module — the comprobante of a sale of the till, issued through «Emitir».

The sale and its comprobante are saved together, before anything goes to SUNAT: there is never a
boleta without its sale. If SUNAT does not answer, the sale is done and bria sends it again.
"""
from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from fastapi import Depends

from app.modules.emission.application.dictation import one_line
from app.modules.emission.application.use_cases import IssueDocument
from app.modules.emission.domain.entities import EmissionLine, SaleInfo
from app.modules.emission.domain.enums import Environment
from app.modules.emission.domain.ports import Activation, SunatGateway
from app.modules.emission.infrastructure.guard import PinGuard, get_guard
from app.modules.emission.infrastructure.notices import Notices, get_notices
from app.modules.emission.infrastructure.persistence.repositories import SqlDocumentRepository
from app.modules.emission.infrastructure.shop import SqlShop
from app.modules.emission.presentation.router import get_activation, get_documents, get_shop, get_sunat
from app.modules.invoicing.domain.enums import ClientDocType, DocumentType
from app.modules.sales.application.dtos import SalesOrderDTO
from app.modules.sales.presentation.schemas import EmitRequest
from app.shared.domain.errors import ForbiddenError
from app.shared.presentation.deps import AuthenticatedUser

CENT = Decimal("0.01")


class SaleComprobantes:
    def __init__(
        self, documents: SqlDocumentRepository, sunat: SunatGateway, shop: SqlShop, activation: Activation | None,
        guard: PinGuard, notices: Notices,
    ) -> None:
        self._documents, self._sunat, self._shop = documents, sunat, shop
        self._activation, self._guard, self._notices = activation, guard, notices

    def check(self, user: AuthenticatedUser, emit: EmitRequest) -> None:
        """Before selling anything: who asks, and the key of a real one."""
        if not user.may("issue_documents"):
            raise ForbiddenError(message="Tu usuario no puede emitir boletas ni facturas. Pídele permiso al administrador.")
        if emit.environment == Environment.PRODUCTION and self._activation and self._activation.live:
            self._guard.check(user.company_id, emit.pin.get_secret_value())

    def issue(
        self, user: AuthenticatedUser, order: SalesOrderDTO, emit: EmitRequest, request_id: UUID, *,
        document_type: str, client_doc_type: str, client_doc_number: str, client_name: str, client_address: str,
    ) -> None:
        known = self._documents.by_request(user.company_id, request_id) is not None
        issued = IssueDocument(self._documents, self._sunat, self._shop, self._activation).execute(
            user.company_id, request_id=request_id, expected=emit.environment,
            document_type=DocumentType(document_type), client_doc_type=ClientDocType(client_doc_type),
            client_doc_number="" if client_doc_type == "none" else client_doc_number.strip(),
            client_name=one_line(client_name)[:250], client_address=one_line(client_address)[:250],
            lines=[
                EmissionLine(
                    one_line(x.product_name)[:250], Decimal(x.quantity), x.unit_price.quantize(CENT), x.product_id, x.discount.quantize(CENT)
                ) for x in order.lines
            ],
            payment_method=order.payment_method,
            sale=SaleInfo(
                order.id, seller=order.seller_name, phone=self._documents.phone(user.company_id),
                payments=tuple((p.method, p.amount) for p in order.payments), received=order.amount_received, change=order.change,
            ),
        )
        if not known:
            self._notices.issued(user.company_id, user.user_id, issued)


def get_sale_comprobantes(
    documents: SqlDocumentRepository = Depends(get_documents),
    sunat: SunatGateway = Depends(get_sunat),
    shop: SqlShop = Depends(get_shop),
    activation: Activation | None = Depends(get_activation),
    guard: PinGuard = Depends(get_guard),
    notices: Notices = Depends(get_notices),
) -> SaleComprobantes:
    return SaleComprobantes(documents, sunat, shop, activation, guard, notices)
