"""Auth module — one-time code storage."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, cast
from uuid import UUID

from sqlalchemy import CursorResult, delete, select, update
from sqlalchemy.orm import Session

from app.modules.auth.infrastructure.persistence.models import AccessCodeModel


class SqlCodeStore:
    def __init__(self, session: Session) -> None:
        self._session = session

    def replace(self, user_id: UUID, purpose: str, code_hash: str, expires_at: datetime) -> None:
        self._session.execute(delete(AccessCodeModel).where(AccessCodeModel.user_id == user_id))
        self._session.add(
            AccessCodeModel(user_id=user_id, purpose=purpose, code_hash=code_hash, attempts=0, expires_at=expires_at)
        )
        self._session.flush()

    def spend_attempt(self, user_id: UUID, purpose: str, max_attempts: int) -> str | None:
        live = (
            AccessCodeModel.user_id == user_id,
            AccessCodeModel.purpose == purpose,
            AccessCodeModel.expires_at > datetime.now(timezone.utc),
        )
        counted = cast(CursorResult[Any], self._session.execute(
            update(AccessCodeModel)
            .where(*live, AccessCodeModel.attempts < max_attempts)
            .values(attempts=AccessCodeModel.attempts + 1)
            .execution_options(synchronize_session=False)
        ))
        # Committed here: a wrong code raises, and the rollback would give the try back.
        self._session.commit()
        if counted.rowcount != 1:
            return None
        return self._session.execute(select(AccessCodeModel.code_hash).where(*live)).scalar_one_or_none()

    def consume(self, user_id: UUID, code_hash: str) -> bool:
        gone = cast(CursorResult[Any], self._session.execute(
            delete(AccessCodeModel).where(
                AccessCodeModel.user_id == user_id, AccessCodeModel.code_hash == code_hash
            )
        ))
        return gone.rowcount == 1
