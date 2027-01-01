# ruff: noqa: F811  (pytest fixtures imported from test_audit_fixes are re-bound as arguments)
"""Dictated sales: what the code does with what the AI heard. Gemini is always simulated here."""
from __future__ import annotations

import base64
import json
import logging
from collections.abc import Generator
from decimal import Decimal
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

import app.main  # noqa: F401  (registers every table before the in-memory database is created)
from app.config import settings
from app.modules.emission.application.dictation import (
    CurrentDraft,
    DictateDocument,
    DictationContext,
    DictationFailedError,
    Heard,
    build_draft,
)
from app.modules.emission.infrastructure import gemini
from app.modules.emission.presentation.router import get_interpreter
from app.shared.presentation.audio import MAX_AUDIO_BYTES
from tests.test_audit_fixes import API, _create_user, _register, client, db_factory  # noqa: F401

RUC = "20123456786"


def _heard(**changes: Any) -> dict[str, Any]:
    return {
        "transcript": "boleta para Rosa, dos jeans a noventa", "document_type": "boleta", "client_doc_number": "",
        "client_name": "Rosa", "client_address": "", "doubts": [],
        "lines": [{"description": "Jean", "quantity": 2, "amount": 90, "amount_is": "each"}], **changes,
    }


def _sold(quantity: Any, amount: Any, amount_is: str) -> dict[str, Any]:
    return _heard(lines=[{"description": "Jean", "quantity": quantity, "amount": amount, "amount_is": amount_is}])


@pytest.mark.parametrize(("heard", "quantity", "price", "doubts"), [
    (_sold(2, 90, "each"), "2", "90.00", 0),
    (_sold(2, 180, "total"), "2", "90.00", 0),
    (_sold(1, 90.5, "unclear"), "1", "90.50", 0),
    (_sold(1.5, 100, "total"), "1.5", "", 1),  # 66.67 x 1.5 is not 100: never rounded behind her back
    (_sold(2, 90, "unclear"), "2", "", 0),  # asked with two buttons, see below
    (_sold(None, 90, "each"), "1", "90.00", 1),
    (_sold(2, None, "each"), "2", "", 1),
    (_sold(-2, -5, "each"), "1", "", 2),
    (_sold("2", True, "each"), "1", "", 2),
])
def test_prices_are_worked_out_or_asked(heard: dict[str, Any], quantity: str, price: str, doubts: int) -> None:
    draft = build_draft(Heard.model_validate(heard))
    assert (draft.lines[0].quantity, draft.lines[0].unit_price, len(draft.doubts)) == (quantity, price, doubts)


def test_a_price_with_two_readings_is_offered_both_ways() -> None:
    line = build_draft(Heard.model_validate(_sold(2, 250, "unclear"))).lines[0]
    assert line.choice is not None and line.unit_price == ""
    assert [(p.quantity, p.unit_price) for p in line.choice.each] == [("2", "250.00")]
    assert [(p.quantity, p.unit_price) for p in line.choice.total] == [("2", "125.00")]


@pytest.mark.parametrize(("quantity", "amount"), [(3, 100), (7, 50), (6, 99.99), (12, 200), (3, 0.05)])
def test_a_total_is_shared_without_losing_a_cent(quantity: int, amount: float) -> None:
    lines = build_draft(Heard.model_validate(_sold(quantity, amount, "total"))).lines
    assert sum(Decimal(x.quantity) * Decimal(x.unit_price) for x in lines) == Decimal(str(amount))
    assert sum(int(x.quantity) for x in lines) == quantity and len(lines) <= 2


@pytest.mark.parametrize(("said", "phone"), [
    ("987654321", "987654321"), ("+51 987 654 321", "987654321"), ("12345678", "12345678"), ("9876543210", ""), ("", ""),
])
def test_phone(said: str, phone: str) -> None:
    draft = build_draft(Heard.model_validate(_heard(client_phone=said)))
    assert draft.client_phone == phone
    # A number that cannot be right is pointed out, never dropped in silence.
    assert any("celular" in d for d in draft.doubts) == bool(said and phone != "987654321")


def test_dictating_only_the_customer_keeps_the_sale() -> None:
    current = CurrentDraft.model_validate(
        {"document_type": "boleta", "lines": [{"description": "Jean", "quantity": "2", "unit_price": "90.00"}]}
    )
    draft = build_draft(Heard.model_validate(_heard(lines=[], client_doc_number="12345678")), current)
    assert [(x.description, x.unit_price) for x in draft.lines] == [("Jean", "90.00")]
    assert draft.client_doc_number == "12345678" and draft.doubts == []


@pytest.mark.parametrize(("said", "number", "document", "doubts"), [
    ("boleta", "12345678", "boleta", 0), ("unknown", "", "boleta", 0), ("unknown", RUC, "factura", 0),
    ("boleta", RUC, "factura", 1), ("factura", "20123456780", "factura", 1), ("boleta", "1234 567", "boleta", 1),
])
def test_document_follows_the_client(said: str, number: str, document: str, doubts: int) -> None:
    draft = build_draft(Heard.model_validate(_heard(document_type=said, client_doc_number=number)))
    assert (draft.document_type.value, len(draft.doubts)) == (document, doubts)
    assert draft.client_doc_number == number.replace(" ", "")


@pytest.mark.parametrize(("document", "first", "again", "number", "result", "doubt", "listens"), [
    ("factura", RUC, [], RUC, "factura", "", 0),
    # Dropped, added or changed digits: it listens again until one adds up.
    ("factura", "2012345678", [RUC], RUC, "factura", "", 1), ("factura", "201234567866", [RUC], RUC, "factura", "", 1),
    ("unknown", "20123456788", ["20123456780", RUC], RUC, "factura", "", 2), ("boleta", "4567891", ["45678912"], "45678912", "boleta", "", 1),
    # None adds up: it is asked, never guessed or cut down to size.
    ("factura", "2012345678", ["20123456780", ""], "20123456780", "factura", "se oyó mal", 2),
    ("unknown", "2012345678", ["", ""], "2012345678", "factura", "escuché 10", 2),
    ("factura", "201234567861", None, "", "factura", "escuché 12", 1),
])
def test_a_number_that_does_not_add_up_is_heard_again(
    document: str, first: str, again: list[str] | None, number: str, result: str, doubt: str, listens: int
) -> None:
    ear = FakeInterpreter()
    ear.result, ear.numbers = _heard(document_type=document, client_doc_number=first), again
    draft = DictateDocument(ear).execute(b"voz", "audio/webm", DictationContext())
    assert (draft.client_doc_number, draft.document_type.value, ear.listens) == (number, result, listens)
    assert [doubt in d for d in draft.doubts] == ([True] if doubt else [])


def test_silence_is_not_a_sale() -> None:
    with pytest.raises(DictationFailedError):
        build_draft(Heard.model_validate(_heard(lines=[], client_name="")))


class FakeInterpreter:
    def __init__(self) -> None:
        self.result: object = _heard()
        self.calls: list[tuple[bytes, str]] = []
        self.context = DictationContext()
        self.numbers: list[str] | None = None  # what each new listen returns; None fails
        self.listens = 0

    def read_number(self, audio: bytes, mime_type: str, *, ruc: bool) -> str:
        self.listens += 1
        if self.numbers is None:
            raise DictationFailedError(message="ocupado")
        return self.numbers[self.listens - 1]

    def interpret(self, audio: bytes, mime_type: str, context: DictationContext) -> object:
        self.context = context
        self.calls.append((audio, mime_type))
        return self.result


@pytest.fixture()
def ear(client: TestClient) -> Generator[FakeInterpreter, None, None]:
    fake = FakeInterpreter()
    app.main.app.dependency_overrides[get_interpreter] = lambda: fake
    yield fake


def _send(client: TestClient, url: str, headers: dict[str, str], content: bytes = b"voz", kind: str = "audio/webm;codecs=opus") -> Any:
    return client.post(f"{url}/dictation", headers=headers, files={"audio": ("a", content, kind)})


def test_dictating_only_fills_the_form(client: TestClient, ear: FakeInterpreter) -> None:
    headers, company_id, _ = _register(client, "dicta", RUC)
    url = f"{API}/companies/{company_id}/electronic-documents"
    res = _send(client, url, headers)
    assert res.status_code == 200, res.text
    assert res.json()["lines"] == [{"description": "Jean", "maybe": None, "quantity": "2", "unit_price": "90.00", "choice": None, "product": None, "options": []}]
    assert ear.calls == [(b"voz", "audio/webm")]
    assert client.get(url, headers=headers).json() == []
    assert _send(client, url, headers, kind="audio/mp4").status_code == 200
    assert ear.calls[-1][1] == "audio/m4a"


def test_a_second_note_carries_what_is_already_written(client: TestClient, ear: FakeInterpreter) -> None:
    headers, company_id, _ = _register(client, "dicta", RUC)
    url = f"{API}/companies/{company_id}/electronic-documents/dictation"
    files = {"audio": ("a", b"voz", "audio/webm")}
    current = {"document_type": "boleta", "lines": [{"description": "Polo", "quantity": "1", "unit_price": "30"}]}
    assert client.post(url, headers=headers, files=files, data={"current": json.dumps(current)}).status_code == 200
    assert ear.context.current is not None and ear.context.current.lines[0].description == "Polo"
    assert "Polo" in gemini.instructions(ear.context)
    for bad in ("{", json.dumps({"document_type": "otro"})):
        assert client.post(url, headers=headers, files=files, data={"current": bad}).status_code in (400, 422)


def test_bad_audio_and_bad_answers_are_explained(client: TestClient, ear: FakeInterpreter) -> None:
    headers, company_id, _ = _register(client, "dicta", RUC)
    url = f"{API}/companies/{company_id}/electronic-documents"
    for content, kind in ((b"", "audio/webm"), (b"x", "text/html"), (b"x" * (MAX_AUDIO_BYTES + 1), "audio/webm")):
        assert _send(client, url, headers, content, kind).status_code in (400, 422)
    assert ear.calls == []
    for result in ([], "hola", {"lines": "x"}, {}):
        ear.result = result
        res = _send(client, url, headers)
        assert res.status_code == 409 and "audio" in res.json()["message"], result


def test_only_who_can_issue_can_dictate(client: TestClient, ear: FakeInterpreter) -> None:
    headers, company_id, _ = _register(client, "dicta", RUC)
    _, seller = _create_user(client, headers, company_id, "ana", "seller")
    other, _, _ = _register(client, "otra", "20100070970")
    url = f"{API}/companies/{company_id}/electronic-documents"
    assert [_send(client, url, h).status_code for h in (seller, other)] == [403, 403]
    assert ear.calls == []


class TestGemini:
    @pytest.fixture(autouse=True)
    def _key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(settings, "gemini_api_key", SecretStr("clave-secreta"))

    def _answer(self, monkeypatch: pytest.MonkeyPatch, status: int, body: Any) -> list[dict[str, Any]]:
        sent: list[dict[str, Any]] = []

        def post(url: str, **kwargs: Any) -> httpx.Response:
            sent.append({"url": url, **kwargs})
            return httpx.Response(status, json=body, request=httpx.Request("POST", url))

        monkeypatch.setattr(gemini.httpx, "post", post)
        return sent

    def test_request_and_answer(self, monkeypatch: pytest.MonkeyPatch) -> None:
        text = json.dumps(_heard())
        sent = self._answer(monkeypatch, 200, {"steps": [
            {"type": "thought"}, {"type": "model_output", "content": [{"type": "text", "text": text}]},
        ]})
        assert gemini.GeminiInterpreter().interpret(b"voz", "audio/webm", DictationContext()) == _heard()
        body = sent[0]["json"]
        assert body["store"] is False and body["model"] == "gemini-3.5-flash-lite"
        assert body["input"][1] == {"type": "audio", "data": base64.b64encode(b"voz").decode(), "mime_type": "audio/webm"}
        assert "clave-secreta" not in sent[0]["url"] + json.dumps(body)

    def test_the_number_alone_is_asked_in_pieces(self, monkeypatch: pytest.MonkeyPatch) -> None:
        text = json.dumps({"parts": [{"said": "veinte", "digits": "20"}, {"said": "cero uno", "digits": "0 1"}]})
        sent = self._answer(monkeypatch, 200, {"steps": [{"type": "model_output", "content": [{"type": "text", "text": text}]}]})
        assert gemini.GeminiInterpreter().read_number(b"voz", "audio/webm", ruc=True) == "2001"
        assert "11 dígitos" in sent[0]["json"]["input"][0]["text"] and sent[0]["json"]["store"] is False

    @pytest.mark.parametrize(("status", "body"), [(429, {}), (400, {"error": "clave-secreta"}), (200, {}), (200, {"steps": []})])
    def test_failures_are_friendly_and_quiet(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, status: int, body: Any
    ) -> None:
        self._answer(monkeypatch, status, body)
        with caplog.at_level(logging.DEBUG), pytest.raises(DictationFailedError):
            gemini.GeminiInterpreter().interpret(b"voz", "audio/webm", DictationContext())
        assert "clave-secreta" not in caplog.text

    @pytest.mark.parametrize(("statuses", "calls"), [([503, 503, 200], 3), ([503] * 9, 4), ([429, 200], 1), ([400, 200], 1)])
    def test_only_an_overload_is_tried_again(self, monkeypatch: pytest.MonkeyPatch, statuses: list[int], calls: int) -> None:
        text = json.dumps(_heard())
        done: list[int] = []

        def post(url: str, **_: Any) -> httpx.Response:
            done.append(statuses[len(done)])
            body = {"steps": [{"type": "model_output", "content": [{"type": "text", "text": text}]}]}
            return httpx.Response(done[-1], json=body, request=httpx.Request("POST", url))

        monkeypatch.setattr(gemini.httpx, "post", post)
        monkeypatch.setattr(gemini.time, "sleep", lambda _: None)
        try:
            assert gemini.GeminiInterpreter().interpret(b"voz", "audio/webm", DictationContext()) == _heard()
            assert statuses[calls - 1] == 200
        except DictationFailedError:
            assert statuses[calls - 1] != 200
        assert len(done) == calls

    def test_without_a_key_nothing_is_sent(self, monkeypatch: pytest.MonkeyPatch) -> None:
        sent = self._answer(monkeypatch, 200, {})
        monkeypatch.setattr(settings, "gemini_api_key", SecretStr(" "))
        with pytest.raises(DictationFailedError):
            gemini.GeminiInterpreter().interpret(b"voz", "audio/webm", DictationContext())
        assert sent == [] and not gemini.is_configured()


def test_something_else_said_while_dictating(client: TestClient, ear: FakeInterpreter) -> None:
    headers, company_id, _ = _register(client, "dicta", RUC)
    url = f"{API}/companies/{company_id}/electronic-documents"
    ear.result = _heard(lines=[], client_name="", intent="other", transcript="Llévame al inicio")
    res = _send(client, url, headers).json()
    assert (res["other"], res["lines"], res["transcript"]) == (True, [], "Llévame al inicio")
    # With products in it, it is a sale, whatever the AI says.
    ear.result = _heard(intent="other")
    assert _send(client, url, headers).json()["other"] is False
    # Correcting, the AI returns the whole form: there the intent decides.
    current = {"document_type": "boleta", "lines": [{"description": "Jean", "quantity": "2", "unit_price": "90"}]}
    files = {"audio": ("a", b"voz", "audio/webm")}
    assert client.post(f"{url}/dictation", headers=headers, files=files, data={"current": json.dumps(current)}).json()["other"] is True


def test_a_sale_can_be_written_too(client: TestClient, ear: FakeInterpreter) -> None:
    headers, company_id, _ = _register(client, "dicta", RUC)
    url = f"{API}/companies/{company_id}/electronic-documents/dictation"
    ear.result = _heard(client_doc_number="123")
    res = client.post(url, headers=headers, data={"text": "dos jeans a 90"})
    assert res.status_code == 200 and res.json()["lines"][0]["description"] == "Jean"
    assert ear.context.text == "dos jeans a 90" and "dos jeans a 90" in gemini.instructions(ear.context)
    assert ear.listens == 0  # there is nothing to listen to again
    assert client.post(url, headers=headers, data={"text": " "}).status_code in (400, 422)
