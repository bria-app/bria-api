"""Emission module — use cases.

A comprobante is saved, numbered and signed first, and only then sent. If SUNAT does not answer
it stays «pendiente» and the very same signed XML is sent again: a network failure can never
turn one sale into two comprobantes.
"""
from __future__ import annotations

import secrets
from datetime import datetime, timezone
from uuid import UUID, uuid4

from app.modules.emission.application.dtos import ElectronicDocumentDTO, EmissionSetupDTO
from app.modules.emission.domain.entities import SERIES, ElectronicDocument, EmissionLine, Issuer, totals
from app.modules.emission.domain.enums import EmissionStatus, Environment
from app.modules.emission.domain.ports import DocumentRepository, SunatGateway
from app.modules.invoicing.domain.enums import ClientDocType, DocumentType
from app.modules.invoicing.domain.exceptions import InvalidInvoiceError
from app.modules.invoicing.domain.services import is_valid_ruc, validate_client
from app.shared.domain.errors import NotFoundError

ENVIRONMENT = Environment.BETA


def issuer_problem(issuer: Issuer) -> str | None:
    if not is_valid_ruc(issuer.ruc):
        return "El RUC con el que se creó esta cuenta no es válido, por eso no puede emitir. Crea la cuenta con el RUC correcto."
    return None


class GetSetup:
    def __init__(self, documents: DocumentRepository, *, dictation: bool, client_lookup: bool = False) -> None:
        self._documents = documents
        self._dictation = dictation
        self._client_lookup = client_lookup

    def execute(self, company_id: UUID) -> EmissionSetupDTO:
        issuer = self._documents.issuer(company_id)
        return EmissionSetupDTO(
            environment=ENVIRONMENT, issuer_name=issuer.name, issuer_ruc=issuer.ruc, problem=issuer_problem(issuer),
            dictation=self._dictation, client_lookup=self._client_lookup,
        )


class ListDocuments:
    def __init__(self, documents: DocumentRepository) -> None:
        self._documents = documents

    def execute(self, company_id: UUID, limit: int) -> list[ElectronicDocumentDTO]:
        return [ElectronicDocumentDTO.from_entity(d) for d in self._documents.latest(company_id, limit)]


class GetDocument:
    def __init__(self, documents: DocumentRepository) -> None:
        self._documents = documents

    def execute(self, company_id: UUID, document_id: UUID, *, lock: bool = False) -> ElectronicDocument:
        document = self._documents.get(company_id, document_id, lock=lock)
        if document is None:
            raise NotFoundError(message="No encontramos ese comprobante. Actualiza la página e inténtalo de nuevo.")
        return document


class GetSharedDocument:
    """What a customer opens from the link. Only accepted comprobantes are shown."""

    def __init__(self, documents: DocumentRepository) -> None:
        self._documents = documents

    def execute(self, token: str) -> ElectronicDocument:
        document = self._documents.by_share_token(token)
        if document is None or document.status != EmissionStatus.ACEPTADO:
            raise NotFoundError(message="Este enlace no es válido. Pide a la tienda que te lo envíe otra vez.")
        return document


def _deliver(document: ElectronicDocument, documents: DocumentRepository, sunat: SunatGateway) -> ElectronicDocumentDTO:
    answer = sunat.send(document)
    document.status, document.sunat_code, document.sunat_message = answer.status, answer.code, answer.message
    document.cdr = answer.cdr
    documents.save_answer(document)
    documents.commit()
    return ElectronicDocumentDTO.from_entity(document)


class IssueDocument:
    def __init__(self, documents: DocumentRepository, sunat: SunatGateway) -> None:
        self._documents = documents
        self._sunat = sunat

    def execute(
        self,
        company_id: UUID,
        *,
        request_id: UUID,
        document_type: DocumentType,
        client_doc_type: ClientDocType,
        client_doc_number: str,
        client_name: str,
        client_address: str,
        lines: list[EmissionLine],
    ) -> ElectronicDocumentDTO:
        issuer = self._documents.lock_issuer(company_id)
        # The same request again (double tap, or the phone lost the answer): never a second one.
        repeated = self._documents.by_request(company_id, request_id)
        if repeated is not None:
            return ElectronicDocumentDTO.from_entity(repeated)

        problem = issuer_problem(issuer)
        if problem:
            raise InvalidInvoiceError(message=problem)
        if any(line.total <= 0 for line in lines):
            raise InvalidInvoiceError(message="El importe de cada línea debe ser mayor a cero.")
        subtotal, igv, total = totals(lines)
        validate_client(document_type, client_doc_type, client_doc_number, client_name, total)

        series = SERIES[(ENVIRONMENT, document_type)]
        document = ElectronicDocument(
            id=uuid4(), company_id=company_id, request_id=request_id, environment=ENVIRONMENT,
            document_type=document_type, series=series,
            correlativo=self._documents.next_correlativo(company_id, ENVIRONMENT, series),
            issuer=issuer, client_doc_type=client_doc_type, client_doc_number=client_doc_number,
            client_name=client_name, client_address=client_address, lines=lines,
            subtotal=subtotal, igv=igv, total=total, issued_at=datetime.now(timezone.utc),
            share_token=secrets.token_urlsafe(24),
            sunat_message="Todavía no se envía a SUNAT.",
        )
        document.xml, document.xml_hash = self._sunat.sign(document)
        self._documents.add(document)
        self._documents.commit()  # numbered and saved before anything leaves; also frees the lock
        return _deliver(document, self._documents, self._sunat)


class ResendDocument:
    def __init__(self, documents: DocumentRepository, sunat: SunatGateway) -> None:
        self._documents = documents
        self._sunat = sunat

    def execute(self, company_id: UUID, document_id: UUID) -> ElectronicDocumentDTO:
        document = GetDocument(self._documents).execute(company_id, document_id, lock=True)
        if document.status != EmissionStatus.PENDIENTE:
            return ElectronicDocumentDTO.from_entity(document)
        return _deliver(document, self._documents, self._sunat)
