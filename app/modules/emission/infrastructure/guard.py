"""The short key asked for each real comprobante: an unlocked phone is not enough to issue.

Few digits, so guessing is what matters: tries are limited, and the hash is made with the server's
secret, which a copy of the database does not have.
"""
from __future__ import annotations

import hashlib
import hmac
from uuid import UUID

from fastapi import Depends
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import settings
from app.modules.auth.application.attempts import AttemptLimiter
from app.modules.auth.presentation.dependencies import get_client_ip, get_password_attempts
from app.modules.companies.infrastructure.persistence.models import CompanyModel
from app.shared.domain.errors import ConflictError, ValidationError
from app.shared.infrastructure.database import get_db
from app.shared.infrastructure.security.hashing import hash_password, verify_password


def _keyed(company_id: UUID, pin: str) -> str:
    return hmac.new(settings.jwt_secret_key.encode(), f"{company_id}:{pin}".encode(), hashlib.sha256).hexdigest()


def pin_problem(pin: str) -> str | None:
    if not (4 <= len(pin) <= 6 and pin.isascii() and pin.isdigit()):
        return "La clave debe tener de 4 a 6 números."
    steps = {int(b) - int(a) for a, b in zip(pin, pin[1:], strict=False)}
    if len(steps) == 1 and steps <= {-1, 0, 1}:
        return "Esa clave es muy fácil de adivinar. Evita números repetidos o seguidos, como 1111 o 1234."
    return None


class PinGuard:
    def __init__(self, session: Session, attempts: AttemptLimiter, ip: str) -> None:
        self._s = session
        self._attempts = attempts
        self._ip = ip

    def _hash(self, company_id: UUID) -> str:
        return self._s.execute(select(CompanyModel.issue_pin_hash).where(CompanyModel.id == company_id)).scalar_one_or_none() or ""

    def is_set(self, company_id: UUID) -> bool:
        return bool(self._hash(company_id))

    def save(self, company_id: UUID, pin: str) -> None:
        problem = pin_problem(pin)
        if problem:
            raise ValidationError(message=problem)
        self._s.execute(
            update(CompanyModel).where(CompanyModel.id == company_id).values(issue_pin_hash=hash_password(_keyed(company_id, pin)))
        )
        self._s.flush()

    def check(self, company_id: UUID, pin: str) -> None:
        kept = self._hash(company_id)
        if not kept:
            raise ConflictError(message="Falta crear la clave de emisión. El dueño la crea en Activar emisión real.")
        if not pin:
            raise ValidationError(message="Escribe tu clave de emisión.")
        with self._attempts.attempt(f"pin:{company_id}", self._ip, "una clave de emisión incorrecta"):
            if not verify_password(_keyed(company_id, pin), kept):
                raise ValidationError(message="La clave de emisión no es correcta. No se emitió nada.")


def get_guard(
    db: Session = Depends(get_db, scope="function"),
    attempts: AttemptLimiter = Depends(get_password_attempts),
    ip: str = Depends(get_client_ip),
) -> PinGuard:
    return PinGuard(db, attempts, ip)
