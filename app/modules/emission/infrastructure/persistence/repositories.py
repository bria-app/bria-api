"""Emission module — SQLAlchemy repository."""
from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, select, update
from sqlalchemy.orm import Session

from app.modules.companies.infrastructure.persistence.models import CompanyModel
from app.modules.emission.domain.entities import ALREADY_REGISTERED, Correction, ElectronicDocument, EmissionLine, Issuer, SaleInfo
from app.modules.emission.domain.enums import CancelReason, EmissionStatus, Environment
from app.modules.emission.infrastructure.persistence.models import ElectronicDocumentModel as Model
from app.modules.emission.infrastructure.persistence.models import EmissionCounterModel as Counter
from app.modules.emission.infrastructure.persistence.models import EmissionCredentialsModel
from app.modules.invoicing.domain.enums import ClientDocType, DocumentType
from app.modules.emission.domain.ports import Activation, Credentials
from app.modules.emission.infrastructure import vault
from app.shared.domain.errors import NotFoundError


def _sale(kept: dict[str, Any] | None) -> SaleInfo | None:
    return SaleInfo(
        UUID(kept["order_id"]), kept["seller"], kept["phone"], tuple((how, Decimal(amount)) for how, amount in kept["payments"]),
        *(None if kept[key] is None else Decimal(kept[key]) for key in ("received", "change")),
    ) if kept else None


def _kept(sale: SaleInfo | None) -> dict[str, Any] | None:
    return {
        "order_id": str(sale.order_id), "seller": sale.seller, "phone": sale.phone,
        "payments": [[how, str(amount)] for how, amount in sale.payments],
        "received": None if sale.received is None else str(sale.received), "change": None if sale.change is None else str(sale.change),
    } if sale else None


def _to_entity(m: Model) -> ElectronicDocument:
    return ElectronicDocument(
        id=m.id, company_id=m.company_id, request_id=m.request_id, environment=Environment(m.environment),
        document_type=DocumentType(m.document_type), series=m.series, correlativo=m.correlativo,
        issuer=Issuer(m.issuer_ruc, m.issuer_name, m.issuer_address, m.issuer_trade_name),
        client_doc_type=ClientDocType(m.client_doc_type), client_doc_number=m.client_doc_number,
        client_name=m.client_name, client_address=m.client_address,
        lines=[
            EmissionLine(
                x["description"], Decimal(x["quantity"]), Decimal(x["unit_price"]), UUID(x["product_id"]) if x.get("product_id") else None,
                Decimal(x.get("discount") or "0"),
            ) for x in m.lines
        ],
        subtotal=m.subtotal, igv=m.igv, total=m.total, issued_at=m.issued_at,
        share_token=m.share_token, status=EmissionStatus(m.status),
        sunat_code=m.sunat_code, sunat_message=m.sunat_message, xml=m.xml, xml_hash=m.xml_hash, cdr=m.cdr,
        corrects=Correction(m.corrects_id, m.corrects_number or "", CancelReason(m.corrects_reason or "01"))
        if m.corrects_id else None,
        payment_method=m.payment_method, sale=_sale(m.sale),
    )


class SqlDocumentRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def _entities(self, models: Sequence[Model]) -> list[ElectronicDocument]:
        """With the credit note that undid each one, if any. A rejected note undoes nothing."""
        found = [_to_entity(m) for m in models]
        notes = self._session.execute(select(Model).where(
            Model.corrects_id.in_([d.id for d in found]), Model.status != EmissionStatus.RECHAZADO.value
        )).scalars()
        by_document = {n.corrects_id: f"{n.series}-{n.correlativo}" for n in notes}
        for document in found:
            document.cancelled_by = by_document.get(document.id, "")
        return found

    def _one(self, model: Model | None) -> ElectronicDocument | None:
        return self._entities([model])[0] if model else None

    def _issuer(self, company_id: UUID, *, lock: bool) -> Issuer:
        query = select(CompanyModel).where(CompanyModel.id == company_id)
        company = self._session.execute(query.with_for_update() if lock else query).scalar_one_or_none()
        if company is None:
            raise NotFoundError(message="No encontramos tu empresa.")
        shop, legal = company.name.strip(), company.legal_name.strip()
        return Issuer(
            company.tax_id.strip()[:11], legal or shop, (company.address or "").strip(),
            trade_name=shop if legal and legal.casefold() != shop.casefold() else "",
        )

    def phone(self, company_id: UUID) -> str:
        return self._session.execute(select(CompanyModel.phone).where(CompanyModel.id == company_id)).scalar_one().strip()

    def legal_name(self, company_id: UUID) -> str:
        return self._session.execute(select(CompanyModel.legal_name).where(CompanyModel.id == company_id)).scalar_one()

    def save_legal_name(self, company_id: UUID, name: str) -> None:
        self._session.execute(update(CompanyModel).where(CompanyModel.id == company_id).values(legal_name=name))
        self._session.flush()

    def lock_issuer(self, company_id: UUID) -> Issuer:
        return self._issuer(company_id, lock=True)

    def issuer(self, company_id: UUID) -> Issuer:
        return self._issuer(company_id, lock=False)

    def get(self, company_id: UUID, document_id: UUID, *, lock: bool = False) -> ElectronicDocument | None:
        query = select(Model).where(Model.id == document_id, Model.company_id == company_id)
        model = self._session.execute(query.with_for_update() if lock else query).scalar_one_or_none()
        return self._one(model)

    def by_request(self, company_id: UUID, request_id: UUID) -> ElectronicDocument | None:
        model = self._session.execute(
            select(Model).where(Model.company_id == company_id, Model.request_id == request_id)
        ).scalar_one_or_none()
        return self._one(model)

    def by_share_token(self, token: str) -> ElectronicDocument | None:
        model = self._session.execute(select(Model).where(Model.share_token == token)).scalar_one_or_none()
        return self._one(model)

    def latest(self, company_id: UUID, limit: int) -> list[ElectronicDocument]:
        rows = self._session.execute(
            select(Model).where(Model.company_id == company_id).order_by(Model.issued_at.desc()).limit(limit)
        ).scalars()
        return self._entities(list(rows))

    def issued_between(self, company_id: UUID, start: datetime, end: datetime) -> list[ElectronicDocument]:
        rows = self._session.execute(
            select(Model).where(Model.company_id == company_id, Model.issued_at >= start, Model.issued_at < end)
            .order_by(Model.issued_at)
        ).scalars()
        return self._entities(list(rows))

    def next_correlativo(self, company_id: UUID, environment: Environment, series: str) -> int:
        last = self._session.execute(
            select(func.max(Model.correlativo)).where(
                Model.company_id == company_id, Model.environment == environment.value, Model.series == series
            )
        ).scalar_one()
        counter = self._counter(company_id, environment, series)
        return max(last or 0, counter.last if counter else 0) + 1

    def _counter(self, company_id: UUID, environment: Environment, series: str) -> Counter | None:
        return self._session.execute(select(Counter).where(
            Counter.company_id == company_id, Counter.environment == environment.value, Counter.series == series
        )).scalar_one_or_none()

    def _count_up_to(self, company_id: UUID, environment: Environment, series: str, number: int) -> Counter:
        counter = self._counter(company_id, environment, series)
        if counter is None:
            counter = Counter(company_id=company_id, environment=environment.value, series=series, last=0, confirmed=0)
            self._session.add(counter)
        counter.last = max(counter.last, number)
        return counter

    def confirm_number(self, company_id: UUID, environment: Environment, series: str, number: int) -> None:
        counter = self._count_up_to(company_id, environment, series, number)
        counter.confirmed = max(counter.confirmed, number)
        self._session.flush()

    def clash(self, company_id: UUID, environment: Environment) -> str:
        rows = self._session.execute(
            select(Model.series, Model.correlativo).outerjoin(Counter, and_(
                Counter.company_id == Model.company_id, Counter.environment == Model.environment,
                Counter.series == Model.series,
            )).where(
                Model.company_id == company_id, Model.environment == environment.value,
                Model.status == EmissionStatus.PENDIENTE.value, Model.sunat_code == ALREADY_REGISTERED,
                Model.correlativo > func.coalesce(Counter.confirmed, 0),
            ).order_by(Model.issued_at.desc()).limit(1)
        ).first()
        return f"{rows.series}-{rows.correlativo}" if rows else ""

    def add(self, d: ElectronicDocument) -> None:
        self._count_up_to(d.company_id, d.environment, d.series, d.correlativo)
        self._session.add(Model(
            id=d.id, company_id=d.company_id, request_id=d.request_id, environment=d.environment.value,
            document_type=d.document_type.value, series=d.series, correlativo=d.correlativo,
            issuer_ruc=d.issuer.ruc, issuer_name=d.issuer.name, issuer_address=d.issuer.address,
            issuer_trade_name=d.issuer.trade_name,
            client_doc_type=d.client_doc_type.value, client_doc_number=d.client_doc_number,
            client_name=d.client_name, client_address=d.client_address,
            lines=[
                {"description": x.description, "quantity": str(x.quantity), "unit_price": str(x.unit_price),
                 **({"product_id": str(x.product_id)} if x.product_id else {}),
                 **({"discount": str(x.discount)} if x.discount else {})}
                for x in d.lines
            ],
            subtotal=d.subtotal, igv=d.igv, total=d.total, issued_at=d.issued_at,
            share_token=d.share_token, status=d.status.value,
            sunat_code=d.sunat_code, sunat_message=d.sunat_message, xml=d.xml, xml_hash=d.xml_hash, cdr=d.cdr,
            corrects_id=d.corrects.document_id if d.corrects else None,
            corrects_number=d.corrects.number if d.corrects else None,
            corrects_reason=d.corrects.reason.value if d.corrects else None,
            payment_method=d.payment_method, sale=_kept(d.sale),
        ))
        self._session.flush()

    def save_answer(self, d: ElectronicDocument) -> None:
        model = self._session.get(Model, d.id)
        assert model is not None
        model.status, model.sunat_code = d.status.value, d.sunat_code[:10]
        model.sunat_message, model.cdr = d.sunat_message[:1000], d.cdr
        self._session.flush()

    def save_payment(self, d: ElectronicDocument) -> None:
        model = self._session.get(Model, d.id)
        assert model is not None
        model.payment_method = d.payment_method
        self._session.flush()

    def commit(self) -> None:
        self._session.commit()


class SqlCredentialRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def _model(self, company_id: UUID) -> EmissionCredentialsModel | None:
        return self._session.execute(
            select(EmissionCredentialsModel).where(EmissionCredentialsModel.company_id == company_id)
        ).scalar_one_or_none()

    def activation(self, company_id: UUID) -> Activation | None:
        m = self._model(company_id)
        return Activation(m.certificate_name, m.certificate_expires_at, m.sol_user_hint, m.live) if m else None

    def credentials(self, company_id: UUID) -> Credentials | None:
        m = self._model(company_id)
        values = vault.unseal(m.sealed) if m else None
        # The company goes inside too: a row copied to another company does not work there.
        if values is None or values.pop("company_id", "") != str(company_id):
            return None
        return Credentials(company_id=company_id, **values)

    def save(self, credentials: Credentials, name: str, expires_at: datetime) -> None:
        m = self._model(credentials.company_id)
        if m is None:
            m = EmissionCredentialsModel(company_id=credentials.company_id)
            self._session.add(m)
        m.sealed = vault.seal({
            "company_id": str(credentials.company_id), "sol_user": credentials.sol_user,
            "sol_password": credentials.sol_password, "key_pem": credentials.key_pem,
            "certificate_pem": credentials.certificate_pem,
        })
        m.certificate_name, m.certificate_expires_at, m.live = name, expires_at, False
        m.sol_user_hint = f"{credentials.sol_user[:2]}…{credentials.sol_user[-2:]}"
        self._session.flush()

    def set_live(self, company_id: UUID, live: bool) -> None:
        m = self._model(company_id)
        if m is not None:
            m.live = live
            self._session.flush()

    def delete(self, company_id: UUID) -> None:
        m = self._model(company_id)
        if m is not None:
            self._session.delete(m)
            self._session.flush()
