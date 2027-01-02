"""Emission module — boletas and facturas sent to SUNAT."""
from __future__ import annotations

import io
import zipfile
from datetime import datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Path, Query, Response, UploadFile
from pydantic import AfterValidator, BaseModel, Field, SecretStr
from pydantic import ValidationError as InvalidBody
from sqlalchemy.orm import Session

from app.modules.emission.application.client_lookup import ClientFoundDTO, ClientRegistry, FindClient
from app.modules.emission.application.dictation import (
    CurrentDraft,
    DictateDocument,
    DictationContext,
    DictationDTO,
    Interpreter,
    one_line,
)
from app.modules.emission.application.dtos import ElectronicDocumentDTO, EmissionSetupDTO
from app.modules.emission.application.use_cases import (
    CancelDocument,
    GetDocument,
    GetSetup,
    GetSharedDocument,
    IssueDocument,
    ListDocuments,
    ResendDocument,
    SetPayment,
)
from app.modules.emission.domain.entities import EmissionLine
from app.modules.emission.domain.enums import CancelReason, Environment
from app.modules.emission.domain.ports import Activation, SunatGateway
from app.modules.emission.infrastructure import decolecta
from app.modules.emission.infrastructure.gemini import GeminiInterpreter, is_configured
from app.modules.emission.infrastructure.guard import PinGuard, get_guard
from app.modules.emission.infrastructure.notices import Notices, get_notices
from app.modules.emission.infrastructure.pdf import render_pdf
from app.modules.emission.infrastructure.persistence.repositories import SqlCredentialRepository, SqlDocumentRepository
from app.modules.emission.infrastructure.retry import gateway
from app.modules.emission.infrastructure.shop import SqlShop
from app.modules.emission.infrastructure.sunat.ubl import LIMA
from app.modules.invoicing.domain.enums import ClientDocType, DocumentType
from app.modules.sales.domain.enums import PaymentMethod
from app.modules.vocabulary.infrastructure.repository import SqlVocabulary
from app.shared.domain.errors import ForbiddenError, ValidationError
from app.shared.infrastructure.database import get_db
from app.shared.presentation.audio import read_voice
from app.shared.presentation.deps import AuthenticatedUser, require_company_access, require_role

router = APIRouter()
#: Without a session, for the customer: only what a secret link opens.
shared_router = APIRouter()


def _required(value: str) -> str:
    if not value:
        raise ValueError("Describe qué vendiste")
    return value


Text = Annotated[str, Field(max_length=250), AfterValidator(one_line)]


def _one_way(value: PaymentMethod) -> PaymentMethod:
    if value == PaymentMethod.MIXTO:
        raise ValueError("Elige una sola forma de pago")
    return value


def _sold_width(value: int) -> int:
    if value not in (58, 80):
        raise ValueError("El papel es de 58 o de 80 mm")
    return value


#: Width of the paper, in millimetres.
Paper = Annotated[int, Query(), AfterValidator(_sold_width)]
OneWay = Annotated[PaymentMethod, AfterValidator(_one_way)]


class LineRequest(BaseModel):
    description: Annotated[Text, AfterValidator(_required)]
    quantity: Decimal = Field(gt=0, le=999_999, decimal_places=3)
    unit_price: Decimal = Field(gt=0, le=9_999_999, decimal_places=2)
    #: A product of the inventory. Without it the line is free text and nothing else moves.
    product_id: UUID | None = None


class IssueRequest(BaseModel):
    #: Made by the app once per comprobante: repeating it returns the same one.
    request_id: UUID
    document_type: DocumentType
    client_doc_type: ClientDocType = ClientDocType.NONE
    client_doc_number: Annotated[str, Field(pattern=r"^(\d{8}|\d{11})?$")] = ""
    client_name: Text = ""
    client_address: Text = ""
    lines: list[LineRequest] = Field(min_length=1, max_length=50)
    #: What the screen said when she pressed. It must match, or nothing is issued.
    environment: Environment = Environment.BETA
    #: Optional: only to close the day.
    payment_method: OneWay | None = None
    #: The short key, only for a real one.
    pin: SecretStr = SecretStr("")


class PaymentRequest(BaseModel):
    payment_method: OneWay


class CancelRequest(BaseModel):
    request_id: UUID
    reason: CancelReason = CancelReason.CANCELLED
    pin: SecretStr = SecretStr("")


def get_documents(db: Session = Depends(get_db, scope="function")) -> SqlDocumentRepository:
    return SqlDocumentRepository(db)


def get_sunat(db: Session = Depends(get_db, scope="function")) -> SunatGateway:
    return gateway(db)


def get_shop(db: Session = Depends(get_db, scope="function")) -> SqlShop:
    return SqlShop(db)


def get_activation(company_id: UUID, db: Session = Depends(get_db, scope="function")) -> Activation | None:
    return SqlCredentialRepository(db).activation(company_id)


def get_interpreter() -> Interpreter:
    return GeminiInterpreter()


def get_registry() -> ClientRegistry:
    return decolecta.DecolectaRegistry()


#: Names the AI is given to recognize the words. More of them make it slower, not better.
MAX_KNOWN = 120
can_issue = Depends(require_role("owner", "admin"))


def _may_issue(user: AuthenticatedUser = Depends(require_company_access)) -> None:
    if not user.may("issue_documents"):
        raise ForbiddenError(message="Tu usuario no puede emitir boletas ni facturas. Pídele permiso al administrador.")


@router.get("/setup", response_model=EmissionSetupDTO)
def get_setup(
    company_id: UUID,
    _: AuthenticatedUser = Depends(require_company_access),
    documents: SqlDocumentRepository = Depends(get_documents),
    activation: Activation | None = Depends(get_activation),
) -> EmissionSetupDTO:
    return GetSetup(documents, dictation=is_configured(), client_lookup=decolecta.is_configured()).execute(
        company_id, activation
    )


@router.get("/clients/{number}", response_model=ClientFoundDTO, dependencies=[Depends(_may_issue)])
def find_client(
    company_id: UUID,
    number: str = Path(pattern=r"^(\d{8}|\d{11})$"),
    _: AuthenticatedUser = Depends(require_company_access),
    registry: ClientRegistry = Depends(get_registry),
) -> ClientFoundDTO:
    return FindClient(registry).execute(number)


@router.get("", response_model=list[ElectronicDocumentDTO])
def list_documents(
    company_id: UUID,
    limit: int = Query(30, ge=1, le=100),
    _: AuthenticatedUser = Depends(require_company_access),
    documents: SqlDocumentRepository = Depends(get_documents),
) -> list[ElectronicDocumentDTO]:
    return ListDocuments(documents).execute(company_id, limit)


@router.post("", response_model=ElectronicDocumentDTO, status_code=201, dependencies=[can_issue])
def issue_document(
    company_id: UUID,
    request: IssueRequest,
    user: AuthenticatedUser = Depends(require_company_access),
    documents: SqlDocumentRepository = Depends(get_documents),
    sunat: SunatGateway = Depends(get_sunat),
    shop: SqlShop = Depends(get_shop),
    activation: Activation | None = Depends(get_activation),
    guard: PinGuard = Depends(get_guard),
    notices: Notices = Depends(get_notices),
) -> ElectronicDocumentDTO:
    # With real issuing on, a request that says «beta» is refused below: nothing real skips the key.
    if request.environment == Environment.PRODUCTION and activation and activation.live:
        guard.check(company_id, request.pin.get_secret_value())
    known = documents.by_request(company_id, request.request_id) is not None
    issued = IssueDocument(documents, sunat, shop, activation).execute(
        company_id,
        expected=request.environment,
        request_id=request.request_id,
        document_type=request.document_type,
        client_doc_type=request.client_doc_type,
        client_doc_number="" if request.client_doc_type == ClientDocType.NONE else request.client_doc_number,
        client_name=request.client_name,
        client_address=request.client_address,
        lines=[
            EmissionLine(x.description, x.quantity, x.unit_price.quantize(Decimal("0.01")), x.product_id) for x in request.lines
        ],
        payment_method=request.payment_method or "",
    )
    if not known:
        notices.issued(company_id, user.user_id, issued)
    return issued


@router.post("/dictation", response_model=DictationDTO, dependencies=[Depends(_may_issue)])
def dictate_document(
    company_id: UUID,
    audio: UploadFile | None = File(None),
    text: str = Form("", max_length=500),
    current: str = Form("", max_length=60_000),
    _: AuthenticatedUser = Depends(require_company_access),
    documents: SqlDocumentRepository = Depends(get_documents),
    interpreter: Interpreter = Depends(get_interpreter),
    shop: SqlShop = Depends(get_shop),
    db: Session = Depends(get_db, scope="function"),
) -> DictationDTO:
    """Fills the form from a recording (or the same thing written, `text`), or updates what it already has (`current`, as JSON).
    Nothing is saved or issued."""
    if not audio and not text.strip():
        raise ValidationError(message="Dicta o escribe la venta.")
    content, mime_type = read_voice(audio) if audio else (b"", "")
    try:
        draft = CurrentDraft.model_validate_json(current) if current else None
    except InvalidBody as error:
        raise ValidationError(message="No pudimos leer lo que ya estaba escrito. Actualiza la página.") from error
    sold = (line.description for document in documents.latest(company_id, 50) for line in document.lines)
    catalog = shop.catalog(company_id)
    known = [*list(dict.fromkeys(sold))[:40], *(p.name for p in catalog)]
    words = SqlVocabulary(db).words(company_id)
    context = DictationContext(brands=words.to_recognize, known_products=list(dict.fromkeys(known))[:MAX_KNOWN], current=draft, text="" if audio else text.strip())
    return DictateDocument(interpreter).execute(content, mime_type, context, catalog, words)


@router.post("/{document_id}/send", response_model=ElectronicDocumentDTO, dependencies=[can_issue])
def resend_document(
    company_id: UUID,
    document_id: UUID,
    _: AuthenticatedUser = Depends(require_company_access),
    documents: SqlDocumentRepository = Depends(get_documents),
    sunat: SunatGateway = Depends(get_sunat),
    shop: SqlShop = Depends(get_shop),
) -> ElectronicDocumentDTO:
    return ResendDocument(documents, sunat, shop).execute(company_id, document_id)


@router.put("/{document_id}/payment", response_model=ElectronicDocumentDTO, dependencies=[can_issue])
def set_payment(
    company_id: UUID,
    document_id: UUID,
    request: PaymentRequest,
    _: AuthenticatedUser = Depends(require_company_access),
    documents: SqlDocumentRepository = Depends(get_documents),
) -> ElectronicDocumentDTO:
    return SetPayment(documents).execute(company_id, document_id, request.payment_method)


@router.post("/{document_id}/cancel", response_model=ElectronicDocumentDTO, status_code=201, dependencies=[can_issue])
def cancel_document(
    company_id: UUID,
    document_id: UUID,
    request: CancelRequest,
    user: AuthenticatedUser = Depends(require_company_access),
    documents: SqlDocumentRepository = Depends(get_documents),
    sunat: SunatGateway = Depends(get_sunat),
    shop: SqlShop = Depends(get_shop),
    guard: PinGuard = Depends(get_guard),
    notices: Notices = Depends(get_notices),
) -> ElectronicDocumentDTO:
    """Returns the credit note."""
    if GetDocument(documents).execute(company_id, document_id).environment == Environment.PRODUCTION:
        guard.check(company_id, request.pin.get_secret_value())
    known = documents.by_request(company_id, request.request_id) is not None
    note = CancelDocument(documents, sunat, shop).execute(
        company_id, document_id, request_id=request.request_id, reason=request.reason
    )
    if not known:
        notices.issued(company_id, user.user_id, note)
    return note


@router.get("/backup", dependencies=[can_issue])
def download_backup(
    company_id: UUID,
    year: int = Query(ge=2020, le=2100),
    month: int = Query(ge=1, le=12),
    _: AuthenticatedUser = Depends(require_company_access),
    documents: SqlDocumentRepository = Depends(get_documents),
) -> Response:
    """A month's signed XML and SUNAT's answers, to keep a copy outside bria."""
    start = datetime(year, month, 1, tzinfo=LIMA)
    end = datetime(year + month // 12, month % 12 + 1, 1, tzinfo=LIMA)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for d in documents.issued_between(company_id, start, end):
            folder = "reales" if d.environment == Environment.PRODUCTION else "pruebas"
            z.writestr(f"{folder}/{d.file_name}.xml", d.xml)
            if d.cdr:
                z.writestr(f"{folder}/R-{d.file_name}.xml", d.cdr)
    return _file(out.getvalue(), f"comprobantes-{year}-{month:02d}.zip", "application/zip")


def _file(content: bytes, name: str, media_type: str) -> Response:
    return Response(content, media_type=media_type, headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/{document_id}/pdf")
def download_pdf(
    company_id: UUID,
    document_id: UUID,
    width: Paper = 80,
    _: AuthenticatedUser = Depends(require_company_access),
    documents: SqlDocumentRepository = Depends(get_documents),
) -> Response:
    document = GetDocument(documents).execute(company_id, document_id)
    return _file(render_pdf(document, width), f"{document.file_name}.pdf", "application/pdf")


@router.get("/{document_id}/xml")
def download_xml(
    company_id: UUID,
    document_id: UUID,
    _: AuthenticatedUser = Depends(require_company_access),
    documents: SqlDocumentRepository = Depends(get_documents),
) -> Response:
    document = GetDocument(documents).execute(company_id, document_id)
    return _file(document.xml, f"{document.file_name}.xml", "application/xml")


@shared_router.get("/{token}.pdf")
def open_shared_pdf(
    token: str = Path(pattern=r"^[\w-]{32}$"), documents: SqlDocumentRepository = Depends(get_documents)
) -> Response:
    document = GetSharedDocument(documents).execute(token)
    return Response(render_pdf(document), media_type="application/pdf", headers={
        "Content-Disposition": f'inline; filename="{document.file_name}.pdf"',
        # It has the customer's data: neither search engines nor shared caches may keep it.
        "Cache-Control": "private, no-store", "X-Robots-Tag": "noindex, nofollow",
        "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
    })
