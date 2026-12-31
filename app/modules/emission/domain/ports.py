"""Emission module domain — ports."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Protocol
from uuid import UUID

from app.modules.emission.domain.entities import ElectronicDocument, Issuer
from app.modules.emission.domain.enums import EmissionStatus, Environment


@dataclass(frozen=True)
class SunatAnswer:
    status: EmissionStatus
    code: str
    message: str
    cdr: bytes | None = None


@dataclass(frozen=True)
class Credentials:
    """What it takes to issue for real. `repr` never shows a secret: it could end up in a log."""

    company_id: UUID
    sol_user: str
    sol_password: str = field(repr=False)
    key_pem: str = field(repr=False)
    certificate_pem: str = field(repr=False)


@dataclass(frozen=True)
class Activation:
    """The part of the credentials that can be shown."""

    certificate_name: str
    certificate_expires_at: datetime
    sol_user_hint: str
    live: bool

    @property
    def expired(self) -> bool:
        return self.certificate_expires_at <= datetime.now(timezone.utc)


class CredentialRepository(Protocol):
    def activation(self, company_id: UUID) -> Activation | None: ...
    def credentials(self, company_id: UUID) -> Credentials | None:
        """Deciphered. None when there are none or they cannot be read with the server's key."""
        ...

    def save(self, credentials: Credentials, name: str, expires_at: datetime) -> None:
        """Always leaves real issuing off."""
        ...

    def set_live(self, company_id: UUID, live: bool) -> None: ...
    def delete(self, company_id: UUID) -> None: ...


class DocumentRepository(Protocol):
    def lock_issuer(self, company_id: UUID) -> Issuer:
        """Reads the company and holds its row, so two emissions never take the same number."""
        ...

    def issuer(self, company_id: UUID) -> Issuer: ...
    def get(self, company_id: UUID, document_id: UUID, *, lock: bool = False) -> ElectronicDocument | None: ...
    def by_request(self, company_id: UUID, request_id: UUID) -> ElectronicDocument | None: ...
    def by_share_token(self, token: str) -> ElectronicDocument | None:
        """The only search without a company: the token itself is the permission."""
        ...

    def latest(self, company_id: UUID, limit: int) -> list[ElectronicDocument]: ...
    def issued_between(self, company_id: UUID, start: datetime, end: datetime) -> list[ElectronicDocument]: ...
    def next_correlativo(self, company_id: UUID, environment: Environment, series: str) -> int:
        """One more than the highest ever used, even if that comprobante is no longer here."""
        ...

    def confirm_number(self, company_id: UUID, environment: Environment, series: str, number: int) -> None:
        """The owner saw in SUNAT that the series got to this number. It never lowers anything."""
        ...

    def clash(self, company_id: UUID, environment: Environment) -> str:
        """A number SUNAT says is taken and nobody has checked yet, or empty."""
        ...

    def add(self, document: ElectronicDocument) -> None: ...
    def save_answer(self, document: ElectronicDocument) -> None: ...
    def save_payment(self, document: ElectronicDocument) -> None: ...
    def commit(self) -> None: ...


class Shop(Protocol):
    """The sales history and the stock. A line without a product touches neither."""

    def sell(self, document: ElectronicDocument) -> None: ...
    def undo(self, company_id: UUID, document_id: UUID, reason: str) -> None:
        """Gives everything back. Once: repeating it changes nothing."""
        ...


class SunatGateway(Protocol):
    def sign(self, document: ElectronicDocument) -> tuple[bytes, str]:
        """(signed XML, digest printed on the comprobante)."""
        ...

    def send(self, document: ElectronicDocument) -> SunatAnswer:
        """Never raises for network trouble: it answers PENDIENTE."""
        ...
