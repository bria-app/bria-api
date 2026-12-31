# ruff: noqa: F811  (pytest fixtures imported from other tests are re-bound as arguments)
"""Nothing real is issued without the key, and the owner hears about each one."""
from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.modules.companies.infrastructure.persistence.models import CompanyModel
from app.modules.emission.infrastructure import notices
from app.modules.emission.infrastructure.guard import pin_problem
from tests.test_audit_fixes import client, db_factory  # noqa: F401
from tests.test_emission import _body
from tests.test_emission_production import PIN, REAL, FakeSunat, _live, _load, _pin, _shop, _switch, net  # noqa: F401


@pytest.fixture()
def outbox(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(settings, "brevo_api_key", SecretStr("prueba"))
    monkeypatch.setattr(settings, "emails_from_email", "bria@tienda.pe")
    monkeypatch.setattr(notices.brevo, "send_email", lambda **email: sent.append(email) or True)
    return sent


def _issue(client: TestClient, headers: dict[str, str], url: str, **changes: Any) -> Any:
    return client.post(url, headers=headers, json=_body(**{"request_id": str(uuid4()), **REAL, **changes}))


@pytest.mark.parametrize(("pin", "good"), [
    ("2580", True), ("90817", True), ("120934", True), ("123", False), ("1234567", False), ("1111", False), ("1234", False),
    ("654321", False), ("25a0", False), ("\u0662\u0665\u0668\u0660", False), ("", False),
])
def test_which_keys_are_accepted(pin: str, good: bool) -> None:
    assert (pin_problem(pin) is None) is good


def test_nothing_real_without_the_key(client: TestClient, net: FakeSunat, db_factory: sessionmaker[Session]) -> None:
    headers, url = _live(client)
    net.calls.clear()
    for pin in ("", "2581"):
        assert _issue(client, headers, url, pin=pin).status_code == 422
    assert client.post(url, headers=headers, json=_body(environment="beta")).status_code == 409  # not a way around
    assert net.calls == [] and client.get(url, headers=headers).json() == []
    issued = _issue(client, headers, url).json()
    assert issued["number"] == "BR01-1"
    cancel = f"{url}/{issued['id']}/cancel"
    assert client.post(cancel, headers=headers, json={"request_id": str(uuid4())}).status_code == 422
    assert client.post(cancel, headers=headers, json={"request_id": str(uuid4()), "pin": PIN}).json()["number"] == "BC01-1"
    with db_factory() as db:
        kept = db.execute(select(CompanyModel.issue_pin_hash)).scalar_one()
    assert PIN not in kept and kept.startswith("$2")
    state = client.get(f"{url}/activation", headers=headers).json()
    assert state["has_pin"] is True and PIN not in str(state) and kept not in str(state)


def test_guessing_stops_at_five(client: TestClient, net: FakeSunat) -> None:
    headers, url = _live(client)
    assert [_issue(client, headers, url, pin=f"97{i}4").status_code for i in range(5)] == [422] * 5
    res = _issue(client, headers, url)  # even the right one
    assert res.status_code == 429 and "clave de emisión incorrecta" in res.json()["message"]
    assert client.get(url, headers=headers).json() == []


def test_test_mode_needs_no_key_and_switching_on_does(client: TestClient, net: FakeSunat, db_factory: sessionmaker[Session]) -> None:
    headers, url = _shop(client)
    assert client.post(url, headers=headers, json=_body()).status_code == 201
    assert _pin(client, headers, url, password="mala").status_code == 422 and _pin(client, headers, url, pin="1234").status_code == 422
    _load(client, headers, url)
    with db_factory() as db:
        db.execute(CompanyModel.__table__.update().values(issue_pin_hash=""))
        db.commit()
    res = _switch(client, headers, url)
    assert res.status_code == 409 and "clave de emisión" in res.json()["message"]


def test_the_owner_hears_about_each_real_one(client: TestClient, net: FakeSunat, outbox: list[dict[str, Any]]) -> None:
    headers, url = _live(client)
    assert [e["subject"] for e in outbox] == [
        "bria: se cambió la clave de emisión", "bria: se cargó un certificado en bria", "bria: se encendió la emisión real"]
    outbox.clear()
    request_id = str(uuid4())
    issued = _issue(client, headers, url, request_id=request_id, client_name="<b>Ana</b>").json()
    _issue(client, headers, url, request_id=request_id)  # the same one again
    assert len(outbox) == 1 and issued["number"] in outbox[0]["subject"] and "Aceptada por SUNAT" in outbox[0]["text"]
    assert "&lt;b&gt;Ana" in outbox[0]["html"] and "<b>Ana" not in outbox[0]["html"]
    client.post(f"{url}/{issued['id']}/cancel", headers=headers, json={"request_id": str(uuid4()), "pin": PIN})
    assert "Nota de crédito BC01-1" in outbox[1]["subject"] and issued["number"] in outbox[1]["text"]
    _switch(client, headers, url, live=False)
    outbox.clear()
    assert client.post(url, headers=headers, json=_body()).status_code == 201 and outbox == []  # a test one


def test_many_a_day_do_not_use_up_the_emails(
    client: TestClient, net: FakeSunat, outbox: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    headers, url = _live(client)
    outbox.clear()
    monkeypatch.setattr(notices, "DAILY", 2)
    for _ in range(4):
        assert _issue(client, headers, url).status_code == 201
    assert len(outbox) == 2 and "ya van 2" in outbox[1]["text"]
