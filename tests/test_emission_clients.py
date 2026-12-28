# ruff: noqa: F811  (pytest fixtures imported from test_audit_fixes are re-bound as arguments)
"""The customer's name from a DNI or RUC. The outside registry is always simulated here."""
from __future__ import annotations

import logging
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.config import settings
from app.modules.emission.infrastructure import decolecta
from tests.test_audit_fixes import API, _create_user, _register, client, db_factory  # noqa: F401

RUC = "20123456786"
COMPANY = {
    "razon_social": "TEXTILES ANDINA S.A.C.", "estado": "ACTIVO", "condicion": "HABIDO",
    "direccion": "JR. GAMARRA 123 ", "distrito": "LA VICTORIA", "provincia": "LIMA",
}
PERSON = {"first_name": "ROSA", "first_last_name": "QUISPE", "second_last_name": "MAMANI"}


@pytest.fixture()
def registry(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {"status": 200, "body": COMPANY, "sent": []}

    def get(url: str, **kwargs: Any) -> httpx.Response:
        state["sent"].append((url, kwargs))
        if state["status"] == 0:
            raise httpx.ConnectTimeout("lento")
        return httpx.Response(state["status"], json=state["body"], request=httpx.Request("GET", url))

    monkeypatch.setattr(settings, "client_lookup_token", SecretStr("token-secreto"))
    monkeypatch.setattr(decolecta.httpx, "get", get)
    return state


def test_company_and_person(client: TestClient, registry: dict[str, Any]) -> None:
    headers, company_id, _ = _register(client, "busca", RUC)
    url = f"{API}/companies/{company_id}/electronic-documents"
    assert client.get(f"{url}/setup", headers=headers).json()["client_lookup"] is True
    assert client.get(f"{url}/clients/{RUC}", headers=headers).json() == {
        "number": RUC, "name": "TEXTILES ANDINA S.A.C.", "address": "JR. GAMARRA 123, LA VICTORIA, LIMA", "warning": "",
    }
    registry["body"] = {**COMPANY, "estado": "BAJA DE OFICIO", "condicion": "NO HABIDO"}
    warned = client.get(f"{url}/clients/{RUC}", headers=headers).json()["warning"]
    assert warned == "SUNAT marca este RUC como baja de oficio y no habido."
    registry["body"] = PERSON
    assert client.get(f"{url}/clients/45678912", headers=headers).json()["name"] == "ROSA QUISPE MAMANI"
    assert [u.rsplit("/", 1)[1] for u, _ in registry["sent"]] == ["ruc", "ruc", "dni"]
    assert registry["sent"][0][1]["headers"] == {"Authorization": "Bearer token-secreto"}


@pytest.mark.parametrize(("status", "body", "answer"), [
    (404, {}, 404), (422, {}, 404), (200, {}, 404), (200, [], 404), (401, {}, 409), (429, {}, 409), (500, {}, 409), (0, {}, 409),
])
def test_without_an_answer_the_name_is_typed(
    client: TestClient, registry: dict[str, Any], caplog: pytest.LogCaptureFixture, status: int, body: Any, answer: int
) -> None:
    headers, company_id, _ = _register(client, "busca", "20100070970")
    registry.update(status=status, body=body)
    with caplog.at_level(logging.WARNING, logger=decolecta.logger.name):
        res = client.get(f"{API}/companies/{company_id}/electronic-documents/clients/{RUC}", headers=headers)
    assert res.status_code == answer and "Escríbelo" in res.json()["message"]
    assert RUC not in caplog.text and "token-secreto" not in caplog.text


def test_nothing_leaves_without_a_token_a_valid_number_or_permission(
    client: TestClient, registry: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    headers, company_id, _ = _register(client, "busca", RUC)
    _, seller = _create_user(client, headers, company_id, "ana", "seller")
    url = f"{API}/companies/{company_id}/electronic-documents/clients"
    assert client.get(f"{url}/{RUC}").status_code == 401
    assert client.get(f"{url}/{RUC}", headers=seller).status_code == 403
    assert client.get(f"{url}/20123456780", headers=headers).status_code == 422
    assert client.get(f"{url}/123", headers=headers).status_code == 422
    monkeypatch.setattr(settings, "client_lookup_token", SecretStr(""))
    assert client.get(f"{url}/{RUC}", headers=headers).status_code == 409
    assert registry["sent"] == []
