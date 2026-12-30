"""One-time codes by email: to sign in without a password, or to choose a new one.

Nothing here tells whether an account exists: asking answers the same for any address, and a wrong
code, an expired one and an unknown account share one message.
"""
from __future__ import annotations

import hashlib
import hmac
import math
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from threading import Lock
from typing import Protocol
from uuid import UUID

from app.config import settings
from app.modules.auth.application.dtos import TokenDTO
from app.modules.auth.application.use_cases.authentication import issue_tokens, password_mark
from app.modules.companies.domain.credentials import ensure_new_password, normalize_email
from app.modules.companies.domain.entities import User
from app.modules.companies.domain.enums import UserStatus
from app.modules.companies.domain.repositories import UserRepository
from app.shared.domain.errors import TooManyAttemptsError, UnauthorizedError, ValidationError
from app.shared.infrastructure.security.hashing import hash_password
from app.shared.infrastructure.security.jwt import create_reset_token, decode_token

MINUTES = 10
MAX_ATTEMPTS = 5
RESEND_SECONDS = 60


class CodePurpose(str, Enum):
    LOGIN = "login"
    PASSWORD = "password"


class CodeStore(Protocol):
    def replace(self, user_id: UUID, purpose: str, code_hash: str, expires_at: datetime) -> None: ...

    def spend_attempt(self, user_id: UUID, purpose: str, max_attempts: int) -> str | None:
        """Counts one try, whatever happens next, and returns the hash; None if no live code is left."""

    def consume(self, user_id: UUID, code_hash: str) -> bool:
        """True for exactly one caller."""


@dataclass(frozen=True)
class CodeEmail:
    to: str
    name: str
    code: str
    purpose: CodePurpose


class SendLimiter:
    """How many codes may be asked for. In memory, like `AttemptLimiter`: the API is one process."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = Lock()
        self._sent: dict[tuple[str, str], list[float]] = {}

    def take(self, email: str, ip: str) -> None:
        """Each email: one a minute, 5 an hour, 10 a day. Each connection: 20 an hour. All together
        250 a day, so nobody uses up the 300 a day of the free plan."""
        rules = [
            (("email", email[:254]), RESEND_SECONDS, 1), (("email", email[:254]), 3600, 5),
            (("email", email[:254]), 86400, 10), (("ip", ip), 3600, 20), (("all", ""), 86400, 250),
        ]
        now = self._clock()
        with self._lock:
            if len(self._sent) > 10_000:
                self._sent = {k: t for k, t in self._sent.items() if now - t[-1] < 86400}
            wait = 0.0
            for key, window, limit in rules:
                recent = [t for t in self._sent.get(key, []) if now - t < window]
                if len(recent) >= limit:
                    wait = max(wait, recent[-limit] + window - now)
            if wait > 0:
                left = f"{math.ceil(wait)} segundos" if wait <= 60 else f"{math.ceil(wait / 60)} minutos"
                raise TooManyAttemptsError(
                    f"Ya pediste un código. Espera {left} para pedir otro.",
                    retry_after=math.ceil(wait),
                )
            for key in {rule[0] for rule in rules}:
                self._sent[key] = [t for t in self._sent.get(key, []) if now - t < 86400] + [now]

    def reset(self) -> None:
        with self._lock:
            self._sent.clear()


def _hash(user_id: UUID, purpose: CodePurpose, code: str) -> str:
    """Keyed: a six-digit code could otherwise be guessed from a copy of the database."""
    message = f"{user_id}:{purpose.value}:{code}".encode()
    return hmac.new(settings.jwt_secret_key.encode(), message, hashlib.sha256).hexdigest()


class RequestCode:
    def __init__(self, users: UserRepository, codes: CodeStore) -> None:
        self._users = users
        self._codes = codes

    def execute(self, *, email: str, purpose: CodePurpose) -> CodeEmail | None:
        """The email to send, or None when that address has no usable account."""
        email = normalize_email(email)
        user = self._users.get_by_email(email) if "@" in email else None
        if user is None or user.id is None or user.email is None or user.status == UserStatus.DISABLED:
            return None
        code = f"{secrets.randbelow(1_000_000):06d}"
        expires = datetime.now(timezone.utc) + timedelta(minutes=MINUTES)
        self._codes.replace(user.id, purpose.value, _hash(user.id, purpose, code), expires)
        return CodeEmail(to=user.email.value, name=user.full_name, code=code, purpose=purpose)


class _RedeemCode:
    def __init__(self, users: UserRepository, codes: CodeStore) -> None:
        self._users = users
        self._codes = codes

    def _redeem(self, email: str, code: str, purpose: CodePurpose) -> User:
        user = self._users.get_by_email(normalize_email(email))
        if user is not None and user.id is not None and user.status != UserStatus.DISABLED:
            given = _hash(user.id, purpose, "".join(code.split()))
            kept = self._codes.spend_attempt(user.id, purpose.value, MAX_ATTEMPTS)
            if kept and hmac.compare_digest(kept, given) and self._codes.consume(user.id, kept):
                return user
        raise UnauthorizedError(message="Ese código no es correcto o ya venció. Revísalo o pide otro.")


class LoginWithCode(_RedeemCode):
    def execute(self, *, email: str, code: str) -> TokenDTO:
        user = self._redeem(email, code, CodePurpose.LOGIN)
        user.record_login()
        self._users.update(user)
        return issue_tokens(user)


class CheckPasswordCode(_RedeemCode):
    def execute(self, *, email: str, code: str) -> str:
        """A short pass to choose the new password. It dies with the old one, so it works once."""
        user = self._redeem(email, code, CodePurpose.PASSWORD)
        return create_reset_token(subject=str(user.id), extra_claims={"pwd": password_mark(user)})


class ResetPassword:
    def __init__(self, users: UserRepository) -> None:
        self._users = users

    def execute(self, *, reset_token: str, new_password: str) -> tuple[User, TokenDTO]:
        expired = ValidationError(message="Pasó mucho tiempo. Pide un código nuevo para cambiar tu contraseña.")
        try:
            claims = decode_token(reset_token)
        except UnauthorizedError:
            raise expired from None
        if claims.get("type") != "reset":
            raise expired
        user = self._users.get_by_id(UUID(str(claims.get("sub"))))
        if (
            user is None
            or user.status == UserStatus.DISABLED
            or not hmac.compare_digest(str(claims.get("pwd")), password_mark(user))
        ):
            raise expired
        ensure_new_password(new_password, "new_password")
        user.hashed_password = hash_password(new_password)
        user.record_login()
        user = self._users.update(user)
        return user, issue_tokens(user)
