"""Switching a company from test mode to real issuing. Only its owner, and with their password."""
from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, UploadFile
from pydantic import AfterValidator, BaseModel, Field, SecretStr
from sqlalchemy.orm import Session

from app.config import settings
from app.modules.auth.application.attempts import AttemptLimiter
from app.modules.auth.presentation.dependencies import get_client_ip, get_password_attempts, get_user_repository
from app.modules.companies.domain.repositories import UserRepository
from app.modules.emission.application.dictation import one_line
from app.modules.emission.application.dtos import ActivationDTO, SeriesDTO
from app.modules.emission.application.use_cases import issuer_problem
from app.modules.emission.domain.entities import SERIES
from app.modules.emission.domain.enums import Environment
from app.modules.emission.domain.ports import Credentials
from app.modules.emission.infrastructure import vault
from app.modules.emission.infrastructure.certificate import read_certificate
from app.modules.emission.infrastructure.guard import PinGuard, get_guard
from app.modules.emission.infrastructure.notices import Notices, get_notices
from app.modules.emission.infrastructure.persistence.repositories import SqlCredentialRepository, SqlDocumentRepository
from app.modules.emission.infrastructure.sunat import production
from app.shared.domain.errors import ConflictError, ValidationError
from app.shared.infrastructure import backup
from app.shared.infrastructure.database import get_db
from app.shared.infrastructure.security.hashing import verify_password
from app.shared.presentation.deps import AuthenticatedUser, require_company_access, require_role

router = APIRouter(dependencies=[Depends(require_role("owner"))])
REAL = Environment.PRODUCTION
REAL_SERIES = {
    series: f"{'Notas de crédito de ' if note else ''}{kind.value}s".capitalize()
    for (environment, kind, note), series in SERIES.items() if environment == REAL
}
MAX_CERTIFICATE_BYTES = 100 * 1024


def _unavailable() -> str | None:
    if not settings.is_production:
        return "La emisión real solo funciona en la versión publicada de bria."
    if not vault.is_configured():
        return "Falta configurar EMISSION_SECRET_KEY en el servidor."
    return None


class _Owner:
    """The request's company, its credentials, and a way to ask for the owner's password again."""

    def __init__(
        self,
        company_id: UUID,
        user: AuthenticatedUser = Depends(require_company_access),
        db: Session = Depends(get_db, scope="function"),
        users: UserRepository = Depends(get_user_repository),
        attempts: AttemptLimiter = Depends(get_password_attempts),
        ip: str = Depends(get_client_ip),
        guard: PinGuard = Depends(get_guard),
        notices: Notices = Depends(get_notices),
    ) -> None:
        self.guard, self._notices = guard, notices
        self.company_id, self.user, self._users, self._attempts, self._ip = company_id, user, users, attempts, ip
        self.credentials = SqlCredentialRepository(db)
        self.documents = SqlDocumentRepository(db)
        self.issuer = self.documents.issuer(company_id)

    def confirm(self, password: SecretStr) -> None:
        """An unlocked phone left on the counter must not be enough."""
        with self._attempts.attempt(f"user:{self.user.user_id}", self._ip):
            account = self._users.get_by_id(self.user.user_id)
            if account is None or not verify_password(password.get_secret_value(), account.hashed_password):
                raise ValidationError(message="Tu contraseña de bria no es correcta.")

    def state(self) -> ActivationDTO:
        found = self.credentials.activation(self.company_id)
        return ActivationDTO(
            unavailable=_unavailable() or issuer_problem(self.issuer), ruc=self.issuer.ruc,
            legal_name=self.documents.legal_name(self.company_id), shop_name=self._shop_name(),
            has_pin=self.guard.is_set(self.company_id), configured=found is not None,
            live=bool(found and found.live), certificate_name=found.certificate_name if found else "",
            certificate_expires_at=found.certificate_expires_at if found else None,
            sol_user_hint=found.sol_user_hint if found else "",
            numbering=[
                SeriesDTO(series=s, name=name, next=self.documents.next_correlativo(self.company_id, REAL, s))
                for s, name in REAL_SERIES.items()
            ],
            clash=self.documents.clash(self.company_id, REAL),
            last_backup_at=backup.last_copy(),
        )

    def tell(self, what: str) -> None:
        self._notices.changed(self.company_id, self.user.user_id, what)

    def _shop_name(self) -> str:
        issuer = self.documents.issuer(self.company_id)
        return issuer.trade_name or issuer.name

    def require_available(self) -> None:
        problem = _unavailable() or issuer_problem(self.issuer)
        if problem:
            raise ConflictError(message=problem)


@router.get("", response_model=ActivationDTO)
def get_activation(owner: _Owner = Depends()) -> ActivationDTO:
    return owner.state()


@router.put("/credentials", response_model=ActivationDTO)
def save_credentials(
    owner: _Owner = Depends(),
    certificate: UploadFile = File(...),
    certificate_password: SecretStr = Form(..., max_length=200),
    sol_user: str = Form(..., max_length=30),
    sol_password: SecretStr = Form(..., min_length=1, max_length=100),
    password: SecretStr = Form(..., max_length=200),
) -> ActivationDTO:
    """Checks and ciphers them. Always leaves test mode on: switching is another step."""
    owner.require_available()
    owner.confirm(password)
    user = sol_user.strip().upper().removeprefix(owner.issuer.ruc)
    if not user.isalnum() or not user.isascii() or len(user) < 3:
        raise ValidationError(message="Escribe el usuario secundario tal como lo creaste en SUNAT, sin espacios.")
    content = certificate.file.read(MAX_CERTIFICATE_BYTES + 1)
    if len(content) > MAX_CERTIFICATE_BYTES:
        raise ValidationError(message="Ese archivo es muy grande para ser un certificado (.p12 o .pfx).")
    read = read_certificate(content, certificate_password.get_secret_value(), owner.issuer.ruc)
    owner.credentials.save(
        Credentials(owner.company_id, user, sol_password.get_secret_value(), read.key_pem, read.pem), read.name, read.expires_at
    )
    owner.tell("Se cargó un certificado en bria")
    return owner.state()


class LegalNameRequest(BaseModel):
    legal_name: Annotated[str, Field(max_length=250), AfterValidator(one_line)]
    password: SecretStr


@router.put("/legal-name", response_model=ActivationDTO)
def save_legal_name(request: LegalNameRequest, owner: _Owner = Depends()) -> ActivationDTO:
    """Only for the comprobantes issued from now on."""
    owner.confirm(request.password)
    if len(request.legal_name) < 3:
        raise ValidationError(message="Escribe el nombre completo o la razón social, tal como figura en SUNAT.")
    owner.documents.save_legal_name(owner.company_id, request.legal_name)
    return owner.state()


class PinRequest(BaseModel):
    pin: SecretStr
    password: SecretStr


@router.put("/pin", response_model=ActivationDTO)
def save_pin(request: PinRequest, owner: _Owner = Depends()) -> ActivationDTO:
    """The short key asked for each real comprobante."""
    owner.confirm(request.password)
    owner.guard.save(owner.company_id, request.pin.get_secret_value())
    owner.tell("Se cambió la clave de emisión")
    return owner.state()


class LiveRequest(BaseModel):
    live: bool
    password: SecretStr
    #: Written again by hand, so nobody turns it on by accident.
    ruc: str = ""


@router.put("/live", response_model=ActivationDTO)
def set_live(request: LiveRequest, owner: _Owner = Depends()) -> ActivationDTO:
    owner.confirm(request.password)
    if request.live:
        owner.require_available()
        found = owner.credentials.activation(owner.company_id)
        credentials = owner.credentials.credentials(owner.company_id)
        if found is None or credentials is None:
            raise ConflictError(message="Primero carga el certificado y el usuario de SUNAT.")
        if not owner.documents.legal_name(owner.company_id):
            raise ConflictError(message="Primero escribe el nombre o razón social que figura en SUNAT.")
        if not owner.guard.is_set(owner.company_id):
            raise ConflictError(message="Primero crea la clave de emisión.")
        if found.expired:
            raise ConflictError(message="El certificado digital venció. Carga uno nuevo.")
        if request.ruc.strip() != owner.issuer.ruc:
            raise ValidationError(message="Escribe el RUC de tu tienda para confirmar.")
        problem = production.access_problem(owner.issuer.ruc, credentials)
        if problem:
            raise ConflictError(message=problem)
    owner.credentials.set_live(owner.company_id, request.live)
    owner.tell("Se encendió la emisión real" if request.live else "Se apagó la emisión real")
    return owner.state()


class NumberingRequest(BaseModel):
    series: str
    #: The last one that appears in SUNAT for that series.
    last: int = Field(ge=0, le=9_000_000)
    password: SecretStr


@router.put("/numbering", response_model=ActivationDTO)
def confirm_numbering(request: NumberingRequest, owner: _Owner = Depends()) -> ActivationDTO:
    """Goes on after the last number SUNAT has. It can only move forward."""
    owner.confirm(request.password)
    if request.series not in REAL_SERIES:
        raise ValidationError(message="Esa serie no es de bria.")
    owner.documents.lock_issuer(owner.company_id)
    clash = owner.documents.clash(owner.company_id, REAL)
    if clash.startswith(f"{request.series}-") and request.last < int(clash.split("-")[1]):
        raise ValidationError(message=f"SUNAT ya tiene el {clash}: escribe ese número o uno mayor.")
    owner.documents.confirm_number(owner.company_id, REAL, request.series, request.last)
    return owner.state()


class DeleteRequest(BaseModel):
    password: SecretStr


@router.post("/delete", response_model=ActivationDTO)
def delete_credentials(request: DeleteRequest, owner: _Owner = Depends()) -> ActivationDTO:
    """Forgets the certificate and the SOL user, and goes back to test mode."""
    owner.confirm(request.password)
    owner.credentials.delete(owner.company_id)
    return owner.state()
