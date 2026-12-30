"""Auth module — presentation DI providers.

Reuses the companies persistence repositories (auth has no entity of its own).
"""
from __future__ import annotations

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.modules.auth.application.attempts import AttemptLimiter
from app.modules.auth.application.codes import SendLimiter
from app.modules.auth.infrastructure.persistence.repositories import SqlCodeStore
from app.modules.companies.infrastructure.persistence.repositories import (
    SqlCompanyRepository,
    SqlUserRepository,
)
from app.shared.infrastructure.database import get_db


def get_company_repository(db: Session = Depends(get_db, scope="function")) -> SqlCompanyRepository:
    return SqlCompanyRepository(db)


def get_user_repository(db: Session = Depends(get_db, scope="function")) -> SqlUserRepository:
    return SqlUserRepository(db)


def get_code_store(db: Session = Depends(get_db, scope="function")) -> SqlCodeStore:
    return SqlCodeStore(db)


#: One of each for the whole process.
password_attempts = AttemptLimiter()
code_sends = SendLimiter()


def get_password_attempts() -> AttemptLimiter:
    return password_attempts


def get_code_sends() -> SendLimiter:
    return code_sends


def get_client_ip(request: Request) -> str:
    """Railway's edge writes `X-Real-IP` over whatever the caller sent; `client` is only its proxy.
    Were it ever forged, the limit per account still holds."""
    return (request.headers.get("x-real-ip") or (request.client.host if request.client else ""))[:64]
