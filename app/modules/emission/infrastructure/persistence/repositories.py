"""Emission module — SQLAlchemy repository."""
from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.companies.infrastructure.persistence.models import CompanyModel
from app.modules.emission.domain.entities import ElectronicDocument, EmissionLine, Issuer
from app.modules.emission.domain.enums import EmissionStatus, Environment
from app.modules.emission.infrastructure.persistence.models import ElectronicDocumentModel as Model
from app.modules.invoicing.domain.enums import ClientDocType, DocumentType
from app.shared.domain.errors import NotFoundError


def _to_entity(m: Model) -> ElectronicDocument:
    return ElectronicDocument(
        id=m.id, company_id=m.company_id, request_id=m.request_id, environment=Environment(m.environment),
        document_type=DocumentType(m.document_type), series=m.series, correlativo=m.correlativo,
        issuer=Issuer(m.issuer_ruc, m.issuer_name, m.issuer_address),
        client_doc_type=ClientDocType(m.client_doc_type), client_doc_number=m.client_doc_number,
        client_name=m.client_name, client_address=m.client_address,
        lines=[
            EmissionLine(x["description"], Decimal(x["quantity"]), Decimal(x["unit_price"])) for x in m.lines
        ],
        subtotal=m.subtotal, igv=m.igv, total=m.total, issued_at=m.issued_at,
        share_token=m.share_token, status=EmissionStatus(m.status),
        sunat_code=m.sunat_code, sunat_message=m.sunat_message, xml=m.xml, xml_hash=m.xml_hash, cdr=m.cdr,
    )


class SqlDocumentRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def _issuer(self, company_id: UUID, *, lock: bool) -> Issuer:
        query = select(CompanyModel).where(CompanyModel.id == company_id)
        company = self._session.execute(query.with_for_update() if lock else query).scalar_one_or_none()
        if company is None:
            raise NotFoundError(message="No encontramos tu empresa.")
        return Issuer(company.tax_id.strip()[:11], company.name.strip(), (company.address or "").strip())

    def lock_issuer(self, company_id: UUID) -> Issuer:
        return self._issuer(company_id, lock=True)

    def issuer(self, company_id: UUID) -> Issuer:
        return self._issuer(company_id, lock=False)

    def get(self, company_id: UUID, document_id: UUID, *, lock: bool = False) -> ElectronicDocument | None:
        query = select(Model).where(Model.id == document_id, Model.company_id == company_id)
        model = self._session.execute(query.with_for_update() if lock else query).scalar_one_or_none()
        return _to_entity(model) if model else None

    def by_request(self, company_id: UUID, request_id: UUID) -> ElectronicDocument | None:
        model = self._session.execute(
            select(Model).where(Model.company_id == company_id, Model.request_id == request_id)
        ).scalar_one_or_none()
        return _to_entity(model) if model else None

    def by_share_token(self, token: str) -> ElectronicDocument | None:
        model = self._session.execute(select(Model).where(Model.share_token == token)).scalar_one_or_none()
        return _to_entity(model) if model else None

    def latest(self, company_id: UUID, limit: int) -> list[ElectronicDocument]:
        rows = self._session.execute(
            select(Model).where(Model.company_id == company_id).order_by(Model.issued_at.desc()).limit(limit)
        ).scalars()
        return [_to_entity(m) for m in rows]

    def next_correlativo(self, company_id: UUID, environment: Environment, series: str) -> int:
        last = self._session.execute(
            select(func.max(Model.correlativo)).where(
                Model.company_id == company_id, Model.environment == environment.value, Model.series == series
            )
        ).scalar_one()
        return (last or 0) + 1

    def add(self, d: ElectronicDocument) -> None:
        self._session.add(Model(
            id=d.id, company_id=d.company_id, request_id=d.request_id, environment=d.environment.value,
            document_type=d.document_type.value, series=d.series, correlativo=d.correlativo,
            issuer_ruc=d.issuer.ruc, issuer_name=d.issuer.name, issuer_address=d.issuer.address,
            client_doc_type=d.client_doc_type.value, client_doc_number=d.client_doc_number,
            client_name=d.client_name, client_address=d.client_address,
            lines=[
                {"description": x.description, "quantity": str(x.quantity), "unit_price": str(x.unit_price)}
                for x in d.lines
            ],
            subtotal=d.subtotal, igv=d.igv, total=d.total, issued_at=d.issued_at,
            share_token=d.share_token, status=d.status.value,
            sunat_code=d.sunat_code, sunat_message=d.sunat_message, xml=d.xml, xml_hash=d.xml_hash, cdr=d.cdr,
        ))
        self._session.flush()

    def save_answer(self, d: ElectronicDocument) -> None:
        model = self._session.get(Model, d.id)
        assert model is not None
        model.status, model.sunat_code = d.status.value, d.sunat_code[:10]
        model.sunat_message, model.cdr = d.sunat_message[:1000], d.cdr
        self._session.flush()

    def commit(self) -> None:
        self._session.commit()
