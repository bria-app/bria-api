"""Emission module — boletas and facturas sent to SUNAT, with free-text lines (no inventory)."""
from __future__ import annotations

import io
import zipfile
from datetime import datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Path, Query, Response, UploadFile
from pydantic import AfterValidator, BaseModel, Field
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
)
from app.modules.emission.domain.entities import EmissionLine
from app.modules.emission.domain.enums import CancelReason, Environment
from app.modules.emission.domain.ports import Activation, SunatGateway
from app.modules.emission.infrastructure import decolecta
from app.modules.emission.infrastructure.gemini import GeminiInterpreter, is_configured
from app.modules.emission.infrastructure.pdf import render_pdf
from app.modules.emission.infrastructure.persistence.repositories import SqlCredentialRepository, SqlDocumentRepository
from app.modules.emission.infrastructure.retry import gateway
from app.modules.emission.infrastructure.sunat.ubl import LIMA
from app.modules.invoicing.domain.enums import ClientDocType, DocumentType
from app.shared.domain.errors import ValidationError
from app.shared.infrastructure.database import get_db
from app.shared.presentation.deps import AuthenticatedUser, require_company_access, require_role

router = APIRouter()
#: Without a session, for the customer: only what a secret link opens.
shared_router = APIRouter()


#: What phones and browsers record, and the name Gemini knows each one by. A minute of voice is
#: well under 1 MB; the limit only stops something that is not a dictation.
AUDIO_TYPES = {
    "audio/webm": "audio/webm", "audio/ogg": "audio/ogg", "audio/mp4": "audio/m4a", "audio/m4a": "audio/m4a",
    "audio/x-m4a": "audio/m4a", "audio/aac": "audio/aac", "audio/mpeg": "audio/mp3", "audio/wav": "audio/wav",
}
MAX_AUDIO_BYTES = 4 * 1024 * 1024


def _required(value: str) -> str:
    if not value:
        raise ValueError("Describe qué vendiste")
    return value


Text = Annotated[str, Field(max_length=250), AfterValidator(one_line)]


class LineRequest(BaseModel):
    description: Annotated[Text, AfterValidator(_required)]
    quantity: Decimal = Field(gt=0, le=999_999, decimal_places=3)
    unit_price: Decimal = Field(gt=0, le=9_999_999, decimal_places=2)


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


class CancelRequest(BaseModel):
    request_id: UUID
    reason: CancelReason = CancelReason.CANCELLED


def get_documents(db: Session = Depends(get_db, scope="function")) -> SqlDocumentRepository:
    return SqlDocumentRepository(db)


def get_sunat(db: Session = Depends(get_db, scope="function")) -> SunatGateway:
    return gateway(db)


def get_activation(company_id: UUID, db: Session = Depends(get_db, scope="function")) -> Activation | None:
    return SqlCredentialRepository(db).activation(company_id)


def get_interpreter() -> Interpreter:
    return GeminiInterpreter()


def get_registry() -> ClientRegistry:
    return decolecta.DecolectaRegistry()


can_issue = Depends(require_role("owner", "admin"))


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


@router.get("/clients/{number}", response_model=ClientFoundDTO, dependencies=[can_issue])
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
    _: AuthenticatedUser = Depends(require_company_access),
    documents: SqlDocumentRepository = Depends(get_documents),
    sunat: SunatGateway = Depends(get_sunat),
    activation: Activation | None = Depends(get_activation),
) -> ElectronicDocumentDTO:
    return IssueDocument(documents, sunat, activation).execute(
        company_id,
        expected=request.environment,
        request_id=request.request_id,
        document_type=request.document_type,
        client_doc_type=request.client_doc_type,
        client_doc_number="" if request.client_doc_type == ClientDocType.NONE else request.client_doc_number,
        client_name=request.client_name,
        client_address=request.client_address,
        lines=[
            EmissionLine(x.description, x.quantity, x.unit_price.quantize(Decimal("0.01"))) for x in request.lines
        ],
    )


@router.post("/dictation", response_model=DictationDTO, dependencies=[can_issue])
def dictate_document(
    company_id: UUID,
    audio: UploadFile = File(...),
    current: str = Form("", max_length=60_000),
    _: AuthenticatedUser = Depends(require_company_access),
    documents: SqlDocumentRepository = Depends(get_documents),
    interpreter: Interpreter = Depends(get_interpreter),
) -> DictationDTO:
    """Fills the form from a recording, or updates what it already has (`current`, as JSON).
    Nothing is saved or issued."""
    mime_type = AUDIO_TYPES.get((audio.content_type or "").split(";")[0].strip().lower())
    if mime_type is None:
        raise ValidationError(message="Este celular grabó en un formato que no podemos leer. Escribe la venta.")
    content = audio.file.read(MAX_AUDIO_BYTES + 1)
    if len(content) > MAX_AUDIO_BYTES:
        raise ValidationError(message="El audio es muy largo. Graba menos de un minuto.")
    if not content:
        raise ValidationError(message="El audio llegó vacío. Grábalo otra vez.")
    try:
        draft = CurrentDraft.model_validate_json(current) if current else None
    except InvalidBody as error:
        raise ValidationError(message="No pudimos leer lo que ya estaba escrito. Actualiza la página.") from error
    sold = (line.description for document in documents.latest(company_id, 50) for line in document.lines)
    context = DictationContext(known_products=list(dict.fromkeys(sold))[:40], current=draft)
    return DictateDocument(interpreter).execute(content, mime_type, context)


@router.post("/{document_id}/send", response_model=ElectronicDocumentDTO, dependencies=[can_issue])
def resend_document(
    company_id: UUID,
    document_id: UUID,
    _: AuthenticatedUser = Depends(require_company_access),
    documents: SqlDocumentRepository = Depends(get_documents),
    sunat: SunatGateway = Depends(get_sunat),
) -> ElectronicDocumentDTO:
    return ResendDocument(documents, sunat).execute(company_id, document_id)


@router.post("/{document_id}/cancel", response_model=ElectronicDocumentDTO, status_code=201, dependencies=[can_issue])
def cancel_document(
    company_id: UUID,
    document_id: UUID,
    request: CancelRequest,
    _: AuthenticatedUser = Depends(require_company_access),
    documents: SqlDocumentRepository = Depends(get_documents),
    sunat: SunatGateway = Depends(get_sunat),
) -> ElectronicDocumentDTO:
    """Returns the credit note."""
    return CancelDocument(documents, sunat).execute(
        company_id, document_id, request_id=request.request_id, reason=request.reason
    )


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
    _: AuthenticatedUser = Depends(require_company_access),
    documents: SqlDocumentRepository = Depends(get_documents),
) -> Response:
    document = GetDocument(documents).execute(company_id, document_id)
    return _file(render_pdf(document), f"{document.file_name}.pdf", "application/pdf")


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
