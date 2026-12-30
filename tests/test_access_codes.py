# ruff: noqa: F811  (pytest fixtures imported from test_audit_fixes are re-bound as arguments)
"""One-time codes by email: they open the right account once, and tell strangers nothing."""
from __future__ import annotations

from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from pydantic import SecretStr
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.modules.auth.application.codes import SendLimiter
from app.modules.auth.infrastructure import emails
from app.modules.auth.infrastructure.persistence.models import AccessCodeModel
from app.modules.auth.presentation.dependencies import code_sends, password_attempts
from app.modules.companies.infrastructure.persistence.models import UserModel
from app.shared.domain.errors import TooManyAttemptsError
from tests.test_audit_fixes import API, _register, client, db_factory  # noqa: F401

EMAIL = "ownera@tienda.pe"


@pytest.fixture()
def outbox(monkeypatch: pytest.MonkeyPatch) -> Generator[list[dict[str, Any]], None, None]:
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(settings, "brevo_api_key", SecretStr("prueba"))
    monkeypatch.setattr(settings, "emails_from_email", "bria@tienda.pe")
    monkeypatch.setattr(emails, "send_email", lambda **email: sent.append(email) or True)
    yield sent


def _ask(client: TestClient, purpose: str, email: str = EMAIL, *, again: bool = True) -> Response:
    if again:
        code_sends.reset()
    return client.post(f"{API}/auth/codes", json={"email": email, "purpose": purpose})


def _code(outbox: list[dict[str, Any]]) -> str:
    return str(outbox[-1]["subject"][:7].replace(" ", ""))


def _use(client: TestClient, purpose: str, code: str, email: str = EMAIL, ip: str = "1.1.1.1") -> Response:
    return client.post(f"{API}/auth/codes/{purpose}", json={"email": email, "code": code}, headers={"X-Real-IP": ip})


def _other(code: str) -> str:
    return f"{(int(code) + 1) % 1_000_000:06d}"


def test_a_code_signs_in_once(client: TestClient, outbox: list[dict[str, Any]]) -> None:
    _, _, user_id = _register(client, "a", "20123456786")
    assert _ask(client, "login", " OwnerA@Tienda.pe ").status_code == 202
    assert outbox[0]["to"] == EMAIL and _code(outbox) in outbox[0]["html"] and _code(outbox) in outbox[0]["text"]
    res = _use(client, "login", f"{_code(outbox)[:3]} {_code(outbox)[3:]}")
    assert res.status_code == 200
    me = client.get(f"{API}/auth/me", headers={"Authorization": f"Bearer {res.json()['access_token']}"})
    assert me.json()["id"] == user_id
    assert _use(client, "login", _code(outbox)).status_code == 401


def test_a_new_password_ends_the_old_one(client: TestClient, outbox: list[dict[str, Any]]) -> None:
    _register(client, "a", "20123456786")
    old = client.post(f"{API}/auth/login", json={"email": EMAIL, "password": "secret123"}).json()["refresh_token"]
    _ask(client, "password")
    token = _use(client, "password", _code(outbox)).json()["reset_token"]
    url = f"{API}/auth/reset-password"
    assert client.post(url, json={"reset_token": token, "new_password": "corta"}).status_code == 422
    done = client.post(url, json={"reset_token": token, "new_password": "nueva-clave-9"})
    assert done.status_code == 200 and done.json()["access_token"]
    assert outbox[-1]["subject"] == "Tu contraseña de bria cambió"
    assert client.post(url, json={"reset_token": token, "new_password": "otra-clave-10"}).status_code == 422
    assert client.post(f"{API}/auth/refresh-token", json={"refresh_token": old}).status_code == 401
    codes = [client.post(f"{API}/auth/login", json={"email": EMAIL, "password": p}).status_code for p in ("secret123", "nueva-clave-9")]
    assert codes == [401, 200]


def test_the_reset_pass_opens_nothing_else(client: TestClient, outbox: list[dict[str, Any]]) -> None:
    headers, _, _ = _register(client, "a", "20123456786")
    _ask(client, "password")
    token = _use(client, "password", _code(outbox)).json()["reset_token"]
    assert client.get(f"{API}/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    assert client.post(f"{API}/auth/refresh-token", json={"refresh_token": token}).status_code == 401
    session = headers["Authorization"].split()[1]
    for other in (session, "no-es-un-token"):
        assert client.post(f"{API}/auth/reset-password", json={"reset_token": other, "new_password": "nueva-clave-9"}).status_code == 422


def test_five_wrong_tries_kill_the_code(client: TestClient, outbox: list[dict[str, Any]]) -> None:
    _register(client, "a", "20123456786")
    _ask(client, "login")
    code = _code(outbox)
    # From five places, so it is the code that gives up and not the limit per connection.
    assert [_use(client, "login", _other(code), ip=f"9.9.9.{i}").status_code for i in range(5)] == [401] * 5
    assert _use(client, "login", code, ip="8.8.8.8").status_code == 401
    password_attempts.reset()
    assert [_use(client, "login", "000000", "nadie@tienda.pe").status_code for _ in range(6)] == [401] * 5 + [429]


def test_codes_expire_and_serve_one_purpose_and_one_account(
    client: TestClient, outbox: list[dict[str, Any]], db_factory: sessionmaker[Session]
) -> None:
    _register(client, "a", "20123456786")
    _register(client, "b", "20123456794")
    _ask(client, "login")
    first = _code(outbox)
    assert _use(client, "password", first).status_code == 401
    assert _use(client, "login", first, "ownerb@tienda.pe").status_code == 401
    _ask(client, "login")
    second = _code(outbox)
    if first != second:
        assert _use(client, "login", first).status_code == 401  # only the last one works
    with db_factory() as db:
        assert second not in db.execute(select(AccessCodeModel.code_hash)).scalar_one()
        db.execute(update(AccessCodeModel).values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)))
        db.commit()
    assert _use(client, "login", second).status_code == 401


def test_strangers_learn_nothing(client: TestClient, outbox: list[dict[str, Any]], db_factory: sessionmaker[Session]) -> None:
    _register(client, "a", "20123456786")
    known, unknown = _ask(client, "login"), _ask(client, "login", "nadie@tienda.pe")
    assert (known.status_code, known.json()) == (unknown.status_code, unknown.json()) and len(outbox) == 1
    wrong = [_use(client, "login", _other(_code(outbox)), e).json() for e in (EMAIL, "nadie@tienda.pe")]
    assert wrong[0] == wrong[1]
    for email in (EMAIL, "nadie@tienda.pe"):
        code_sends.reset()
        assert [_ask(client, "login", email, again=False).status_code for _ in range(2)] == [202, 429]
    with db_factory() as db:
        db.execute(update(UserModel).values(status="disabled"))
        db.commit()
    before = len(outbox)
    assert _ask(client, "login").status_code == 202 and len(outbox) == before


def test_off_without_a_key(client: TestClient) -> None:
    assert client.get(f"{API}/auth/options").json() == {"email_codes": False}
    assert _ask(client, "login").status_code == 422


def test_send_limits() -> None:
    now = [0.0]
    limiter = SendLimiter(lambda: now[0])

    def allowed(email: str, ip: str) -> bool:
        try:
            limiter.take(email, ip)
        except TooManyAttemptsError:
            return False
        return True

    assert allowed("a", "1") and not allowed("a", "2")
    sent = 1
    for _ in range(24 * 60 - 1):
        now[0] += 60
        sent += allowed("a", "1")
    assert sent == 10
    limiter.reset()
    assert sum(allowed(f"a{i}", "1") for i in range(30)) == 20
    limiter.reset()
    assert sum(allowed(f"a{i}", str(i)) for i in range(300)) == 250


def test_the_name_cannot_inject_html() -> None:
    from app.modules.auth.application.codes import CodeEmail, CodePurpose

    sent: list[dict[str, Any]] = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(emails, "send_email", lambda **e: sent.append(e) or True)
        emails.send_code(CodeEmail(to=EMAIL, name="<img/src=x>", code="012345", purpose=CodePurpose.LOGIN))
    assert "<img/src=x>" not in sent[0]["html"] and "012345" in sent[0]["html"]
