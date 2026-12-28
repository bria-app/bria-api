# ruff: noqa: F811  (pytest fixtures imported from test_audit_fixes are re-bound as arguments)
"""Password guessing is slowed down, without shutting out the real owner."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from httpx import Response

from app.modules.auth.application import attempts
from app.modules.auth.application.attempts import AttemptLimiter
from app.shared.domain.errors import TooManyAttemptsError, UnauthorizedError
from tests.test_audit_fixes import API, _register, client, db_factory  # noqa: F401

EMAIL = "ownera@tienda.pe"


def _login(client: TestClient, password: str, *, email: str = EMAIL, ip: str = "1.1.1.1") -> Response:
    return client.post(f"{API}/auth/login", json={"email": email, "password": password}, headers={"X-Real-IP": ip})


def test_five_wrong_passwords_make_that_connection_wait(client: TestClient) -> None:
    _register(client, "a", "20123456786")
    codes = [_login(client, "mala", email=e).status_code for e in (EMAIL, EMAIL.upper(), f" {EMAIL} ", EMAIL, EMAIL)]
    assert codes == [401] * 5
    res = _login(client, "secret123")  # even the right one: otherwise it would confirm a guess
    assert res.status_code == 429 and "Espera 15 minutos" in res.json()["message"]
    assert 0 < int(res.headers["retry-after"]) <= 900
    assert _login(client, "secret123", ip="2.2.2.2").status_code == 200  # the owner, elsewhere


def test_signing_in_starts_the_count_over(client: TestClient) -> None:
    _register(client, "a", "20123456786")
    for _ in range(3):
        assert [_login(client, "mala").status_code for _ in range(4)] == [401] * 4
        assert _login(client, "secret123").status_code == 200


def test_unknown_accounts_answer_the_same(client: TestClient) -> None:
    _register(client, "a", "20123456786")
    known, unknown = ([_login(client, "mala", email=e) for _ in range(6)] for e in (EMAIL, "nadie@tienda.pe"))
    assert [(r.status_code, r.json()["message"]) for r in known] == [(r.status_code, r.json()["message"]) for r in unknown]


def test_a_changed_password_ends_the_other_sessions(client: TestClient) -> None:
    headers, _, _ = _register(client, "a", "20123456786")
    old = _login(client, "secret123").json()["refresh_token"]
    url = f"{API}/auth/refresh-token"
    assert client.post(url, json={"refresh_token": old}).status_code == 200
    body = {"current_password": "secret123", "new_password": "otra-clave-9"}
    assert client.patch(f"{API}/auth/me/password", headers=headers, json=body).status_code == 200
    assert client.post(url, json={"refresh_token": old}).status_code == 401
    new = _login(client, "otra-clave-9").json()["refresh_token"]
    assert client.post(url, json={"refresh_token": new}).status_code == 200


def test_changing_the_password_is_limited_too(client: TestClient) -> None:
    headers, _, _ = _register(client, "a", "20123456786")
    body = {"current_password": "mala", "new_password": "otra-clave-9"}
    codes = [client.patch(f"{API}/auth/me/password", headers=headers, json=body).status_code for _ in range(6)]
    assert codes == [422] * 5 + [429]


def _fail(limiter: AttemptLimiter, account: str, ip: str) -> None:
    with pytest.raises(UnauthorizedError), limiter.attempt(account, ip):
        raise UnauthorizedError()


def test_wait_ends_and_wider_limits() -> None:
    now = [0.0]
    limiter = AttemptLimiter(lambda: now[0])
    for _ in range(5):
        _fail(limiter, "a", "ip")
    now[0] = attempts.WINDOW_SECONDS - 1
    with pytest.raises(TooManyAttemptsError, match="1 minuto "), limiter.attempt("a", "ip"):
        pass
    now[0] += 1
    _fail(limiter, "a", "ip")

    limiter.reset()
    for i in range(attempts.PER_ACCOUNT):
        _fail(limiter, "a", f"ip{i}")
    with pytest.raises(TooManyAttemptsError), limiter.attempt("a", "otra"):
        pass
    limiter.reset()
    for i in range(attempts.PER_IP):
        _fail(limiter, f"a{i}", "ip")
    with pytest.raises(TooManyAttemptsError), limiter.attempt("otra", "ip"):
        pass


def test_simultaneous_guesses_do_not_slip_through() -> None:
    limiter, together = AttemptLimiter(), Barrier(20)

    def guess(_: int) -> bool:
        together.wait()
        try:
            with limiter.attempt("a", "ip"):
                raise UnauthorizedError()
        except TooManyAttemptsError:
            return False
        except UnauthorizedError:
            return True

    with ThreadPoolExecutor(20) as pool:
        assert sum(pool.map(guess, range(20))) == attempts.PER_ACCOUNT_AND_IP


def test_memory_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(attempts, "MAX_KEYS", 50)
    limiter = AttemptLimiter()
    for i in range(200):
        _fail(limiter, f"a{i}", f"ip{i}")
    assert len(limiter._failures) <= 50
