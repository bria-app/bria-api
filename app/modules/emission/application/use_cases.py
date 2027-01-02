"""Emission module — use cases.

A comprobante is saved, numbered and signed first, and only then sent. If SUNAT does not answer
it stays «pendiente» and the very same signed XML is sent again: a network failure can never
turn one sale into two comprobantes.
"""
from __future__ import annotations

import secrets
from dataclasses import replace
from datetime import datetime, timezone
from uuid import UUID, uuid4

from app.modules.emission.application.dtos import ElectronicDocumentDTO, EmissionSetupDTO
from app.modules.emission.domain.entities import SERIES, Correction, ElectronicDocument, EmissionLine, Issuer, SaleInfo, totals
from app.modules.emission.domain.enums import CancelReason, EmissionStatus, Environment
from app.modules.emission.domain.ports import Activation, DocumentRepository, Shop, SunatGateway
from app.modules.invoicing.domain.enums import ClientDocType, DocumentType
from app.modules.invoicing.domain.exceptions import InvalidInvoiceError
from app.modules.invoicing.domain.services import is_valid_ruc, validate_client
from app.shared.domain.errors import ConflictError, NotFoundError

def issuer_problem(issuer: Issuer) -> str | None:
    if not is_valid_ruc(issuer.ruc):
        return "El RUC con el que se creó esta cuenta no es válido, por eso no puede emitir. Crea la cuenta con el RUC correcto."
    return None


def current_environment(activation: Activation | None) -> Environment:
    return Environment.PRODUCTION if activation and activation.live else Environment.BETA


def activation_problem(activation: Activation | None) -> str | None:
    # Never falls back to test mode by itself: she would hand over comprobantes without value.
    if activation and activation.live and activation.expired:
        return "El certificado digital venció. Carga uno nuevo en Activar emisión real."
    return None


def numbering_problem(documents: DocumentRepository, company_id: UUID, environment: Environment) -> str | None:
    """Goes on only after a person looks: the next numbers could be taken as well (a restored copy)."""
    taken = documents.clash(company_id, environment) if environment == Environment.PRODUCTION else ""
    if not taken:
        return None
    return (
        f"SUNAT ya tenía registrado el número {taken}. bria se detuvo para no repetir números. "
        "El dueño debe revisar el último número en SUNAT y escribirlo en Activar emisión real."
    )


class GetSetup:
    def __init__(self, documents: DocumentRepository, *, dictation: bool, client_lookup: bool = False) -> None:
        self._documents = documents
        self._dictation = dictation
        self._client_lookup = client_lookup

    def execute(self, company_id: UUID, activation: Activation | None = None) -> EmissionSetupDTO:
        issuer = self._documents.issuer(company_id)
        environment = current_environment(activation)
        return EmissionSetupDTO(
            environment=environment, issuer_name=issuer.name, issuer_ruc=issuer.ruc,
            problem=issuer_problem(issuer) or activation_problem(activation)
            or numbering_problem(self._documents, company_id, environment),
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


class ModeChangedError(ConflictError):
    """The screen said test and the account is live, or the other way round."""


MODE_CHANGED = "bria cambió entre modo prueba y emisión real. Actualiza la página y revisa antes de emitir."


def _deliver(document: ElectronicDocument, documents: DocumentRepository, sunat: SunatGateway, shop: Shop) -> ElectronicDocumentDTO:
    answer = sunat.send(document)
    document.status, document.sunat_code, document.sunat_message = answer.status, answer.code, answer.message
    document.cdr = answer.cdr
    documents.save_answer(document)
    # A rejected comprobante sold nothing; an accepted note brings the units of its comprobante back.
    if document.corrects and answer.status == EmissionStatus.ACEPTADO:
        shop.undo(document.company_id, document.corrects.document_id, f"Nota de crédito {document.number}")
    # (At the till the customer already paid and left with it: the sale stands, and needs another one.)
    elif not document.corrects and not document.sale and answer.status == EmissionStatus.RECHAZADO:
        shop.undo(document.company_id, document.id, f"SUNAT rechazó {document.number}")
    documents.commit()
    return ElectronicDocumentDTO.from_entity(document)


class IssueDocument:
    def __init__(self, documents: DocumentRepository, sunat: SunatGateway, shop: Shop, activation: Activation | None = None) -> None:
        self._documents = documents
        self._shop = shop
        self._sunat = sunat
        self._activation = activation

    def execute(
        self,
        company_id: UUID,
        *,
        request_id: UUID,
        expected: Environment = Environment.BETA,
        document_type: DocumentType,
        client_doc_type: ClientDocType,
        client_doc_number: str,
        client_name: str,
        client_address: str,
        lines: list[EmissionLine],
        payment_method: str = "",
        sale: SaleInfo | None = None,
    ) -> ElectronicDocumentDTO:
        issuer = self._documents.lock_issuer(company_id)
        # The same request again (double tap, or the phone lost the answer): never a second one.
        repeated = self._documents.by_request(company_id, request_id)
        if repeated is not None:
            return ElectronicDocumentDTO.from_entity(repeated)

        environment = current_environment(self._activation)
        if expected != environment:
            raise ModeChangedError(message=MODE_CHANGED)
        problem = (
            issuer_problem(issuer) or activation_problem(self._activation)
            or numbering_problem(self._documents, company_id, environment)
        )
        if problem:
            raise InvalidInvoiceError(message=problem)
        if any(line.total <= 0 for line in lines):
            raise InvalidInvoiceError(message="El importe de cada línea debe ser mayor a cero.")
        for line in lines:
            if line.product_id and line.quantity != line.quantity.to_integral_value():
                raise InvalidInvoiceError(message=f"«{line.description}» es de tu inventario: escribe una cantidad entera.")
        subtotal, igv, total = totals(lines)
        validate_client(document_type, client_doc_type, client_doc_number, client_name, total)

        series = SERIES[(environment, document_type, False)]
        document = ElectronicDocument(
            id=uuid4(), company_id=company_id, request_id=request_id, environment=environment,
            document_type=document_type, series=series,
            correlativo=self._documents.next_correlativo(company_id, environment, series),
            issuer=issuer, client_doc_type=client_doc_type, client_doc_number=client_doc_number,
            client_name=client_name, client_address=client_address, lines=lines,
            subtotal=subtotal, igv=igv, total=total, issued_at=datetime.now(timezone.utc),
            share_token=secrets.token_urlsafe(24),
            sunat_message="Todavía no se envía a SUNAT.", payment_method=payment_method, sale=sale,
        )
        document.xml, document.xml_hash = self._sunat.sign(document)
        self._documents.add(document)
        self._shop.sell(document)
        self._documents.commit()  # numbered and saved before anything leaves; also frees the lock
        return _deliver(document, self._documents, self._sunat, self._shop)


class SetPayment:
    """How she was paid, said afterwards. The comprobante itself does not change."""

    def __init__(self, documents: DocumentRepository) -> None:
        self._documents = documents

    def execute(self, company_id: UUID, document_id: UUID, payment_method: str) -> ElectronicDocumentDTO:
        document = GetDocument(self._documents).execute(company_id, document_id)
        if document.sale:
            raise InvalidInvoiceError(message="Este comprobante es de una venta de Caja: ya dice cómo pagó.")
        document.payment_method = payment_method
        self._documents.save_payment(document)
        return ElectronicDocumentDTO.from_entity(document)


class ResendDocument:
    def __init__(self, documents: DocumentRepository, sunat: SunatGateway, shop: Shop) -> None:
        self._documents = documents
        self._shop = shop
        self._sunat = sunat

    def execute(self, company_id: UUID, document_id: UUID) -> ElectronicDocumentDTO:
        document = GetDocument(self._documents).execute(company_id, document_id, lock=True)
        if document.status != EmissionStatus.PENDIENTE:
            return ElectronicDocumentDTO.from_entity(document)
        return _deliver(document, self._documents, self._sunat, self._shop)


class CancelDocument:
    """Undoes a whole comprobante with a credit note, the way that works once it was handed over.

    The note goes where the comprobante went and repeats its amounts, as SUNAT demands: one note,
    one comprobante, never for more than it.
    """

    def __init__(self, documents: DocumentRepository, sunat: SunatGateway, shop: Shop) -> None:
        self._documents = documents
        self._shop = shop
        self._sunat = sunat

    def execute(self, company_id: UUID, document_id: UUID, *, request_id: UUID, reason: CancelReason) -> ElectronicDocumentDTO:
        self._documents.lock_issuer(company_id)
        repeated = self._documents.by_request(company_id, request_id)
        if repeated is not None:
            return ElectronicDocumentDTO.from_entity(repeated)
        original = GetDocument(self._documents).execute(company_id, document_id)
        if original.corrects:
            raise InvalidInvoiceError(message="Una nota de crédito no se puede anular desde bria.")
        if original.status != EmissionStatus.ACEPTADO:
            raise InvalidInvoiceError(message="Solo se anula un comprobante que SUNAT ya aceptó.")
        if original.cancelled_by:
            raise InvalidInvoiceError(message=f"Ya se anuló con la nota de crédito {original.cancelled_by}.")
        problem = numbering_problem(self._documents, company_id, original.environment)
        if problem:
            raise InvalidInvoiceError(message=problem)
        series = SERIES[(original.environment, original.document_type, True)]
        note = replace(
            original, id=uuid4(), request_id=request_id, series=series,
            correlativo=self._documents.next_correlativo(company_id, original.environment, series),
            issued_at=datetime.now(timezone.utc), share_token=secrets.token_urlsafe(24),
            status=EmissionStatus.PENDIENTE, sunat_code="", sunat_message="Todavía no se envía a SUNAT.",
            xml=b"", xml_hash="", cdr=None, corrects=Correction(original.id, original.number, reason),
        )
        note.xml, note.xml_hash = self._sunat.sign(note)
        self._documents.add(note)
        self._documents.commit()
        return _deliver(note, self._documents, self._sunat, self._shop)
