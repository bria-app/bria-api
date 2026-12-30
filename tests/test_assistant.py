# ruff: noqa: F811  (pytest fixtures imported from test_audit_fixes are re-bound as arguments)
"""«Habla con bria»: every figure comes from the records. The AI and SUNAT are always simulated."""
from __future__ import annotations

import base64
import threading
import time
from collections.abc import Generator
from datetime import date, timedelta
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

import app.main  # noqa: F401
from app.modules.assistant.application.answers import SCREENS, Period, Question, Screen, Topic, dates_of, matches
from app.config import settings
from app.modules.assistant.infrastructure import listener as gemini_listener, voice
from app.modules.assistant.presentation.router import get_listener
from app.modules.emission.application.dictation import DictationFailedError
from app.modules.emission.domain.enums import EmissionStatus
from app.modules.emission.domain.ports import SunatAnswer
from app.modules.emission.presentation.router import get_sunat
from tests.test_audit_fixes import API, _create_user, _register, client, db_factory  # noqa: F401
from tests.test_emission import _body

RUC = "20123456786"
TODAY = date(2026, 12, 29)  # a Tuesday


class FakeListener:
    def __init__(self) -> None:
        self.question = Question()
        self.calls: list[tuple[Any, ...]] = []

    def understand(self, *args: Any) -> Question:
        self.calls.append(args)
        return self.question


class FakeSunat:
    status = EmissionStatus.ACEPTADO

    def sign(self, _: Any) -> tuple[bytes, str]:
        return b"<x/>", "h"

    def send(self, _: Any) -> SunatAnswer:
        return SunatAnswer(self.status, "0", "ok")


@pytest.fixture()
def ear(client: TestClient) -> Generator[FakeListener, None, None]:
    fake = FakeListener()
    app.main.app.dependency_overrides[get_listener] = lambda: fake
    app.main.app.dependency_overrides[get_sunat] = FakeSunat
    yield fake
    FakeSunat.status = EmissionStatus.ACEPTADO


class Shop:
    def __init__(self, client: TestClient, ear: FakeListener, suffix: str = "habla", ruc: str = RUC) -> None:
        self.client, self.ear = client, ear
        self.headers, self.id, _ = _register(client, suffix, ruc)
        self.url = f"{API}/companies/{self.id}"

    def issue(self, name: str = "", *lines: tuple[str, str, str]) -> dict[str, Any]:
        sold = [{"description": d, "quantity": q, "unit_price": p} for d, q, p in lines or (("Jean", "1", "90.00"),)]
        res = self.client.post(f"{self.url}/electronic-documents", headers=self.headers, json=_body(
            request_id=str(uuid4()), client_doc_type="none", client_doc_number="", client_name=name, lines=sold))
        assert res.status_code == 201, res.text
        return dict(res.json())

    def ask(self, **question: Any) -> dict[str, Any]:
        self.ear.question = Question(transcript="…", **question)
        res = self.client.post(f"{self.url}/assistant/ask", headers=self.headers, data={"text": "…"})
        assert res.status_code == 200, res.text
        return dict(res.json())


def test_sales_count_only_what_stands(client: TestClient, ear: FakeListener) -> None:
    shop = Shop(client, ear)
    assert "no hay ventas" in shop.ask(topic=Topic.SALES)["answer"]
    shop.issue("", ("Jean", "2", "90.00"))
    undone = shop.issue("", ("Casaca", "1", "200.00"))
    FakeSunat.status = EmissionStatus.RECHAZADO
    shop.issue("", ("Polo", "1", "500.00"))
    FakeSunat.status = EmissionStatus.ACEPTADO
    res = client.post(f"{shop.url}/electronic-documents/{undone['id']}/cancel", headers=shop.headers, json={"request_id": str(uuid4())})
    assert res.status_code == 201
    answer = shop.ask(topic=Topic.SALES, period=Period.TODAY)
    assert answer["answer"] == "Hoy vendiste S/ 180.00 en 1 venta. Son comprobantes de prueba."
    assert "no hay ventas" in shop.ask(topic=Topic.SALES, period=Period.YESTERDAY)["answer"]


def test_products_and_customers(client: TestClient, ear: FakeListener) -> None:
    shop = Shop(client, ear)
    shop.issue("Rosa Quispe", ("Jean azul", "2", "90.00"), ("Casaca", "1", "120.00"))
    shop.issue("Rósa Quispe", ("jeans azules", "3", "80.00"))
    top = shop.ask(topic=Topic.TOP_PRODUCTS)
    assert "Jean azul: 5 por S/ 420.00" in top["answer"] and len(top["rows"]) == 2
    assert "vendiste 5 de «jeans»" in shop.ask(topic=Topic.PRODUCT_SALES, subject="jeans")["answer"]
    rosa = shop.ask(topic=Topic.CUSTOMER, subject="la señora Rosa")
    assert "compró 3 jeans azules por S/ 240.00" in rosa["answer"] and len(rosa["rows"]) == 2
    assert "No encuentro" in shop.ask(topic=Topic.CUSTOMER, subject="Marta")["answer"]
    assert shop.ask(topic=Topic.PENDING)["answer"].startswith("Todo está en orden")


def test_stock_and_till(client: TestClient, ear: FakeListener) -> None:
    shop = Shop(client, ear)
    assert "No encuentro «jean» en tus ventas" in shop.ask(topic=Topic.STOCK, subject="jean")["answer"]
    assert "Todavía no tienes productos" in shop.ask(topic=Topic.LOW_STOCK)["answer"]
    made = client.post(f"{shop.url}/products", headers=shop.headers, json={
        "sku": "J1", "name": "Jean clásico", "unit_cost": "40", "unit_price": "90", "safety_stock": 5})
    assert made.status_code == 201, made.text
    pid = made.json()["id"]
    moved = client.post(f"{shop.url}/inventory/movements", headers=shop.headers, json={
        "product_id": pid, "movement_type": "inbound", "quantity": 4, "reason": "inicio"})
    assert moved.status_code == 201, moved.text
    assert shop.ask(topic=Topic.STOCK, subject="jeans")["answer"] == "Jean clásico: cuesta S/ 90.00 y quedan 4."
    assert shop.ask(topic=Topic.LOW_STOCK)["rows"] == [{"label": "Jean clásico", "value": "hay 4"}]
    sold = client.post(f"{shop.url}/sales-orders", headers=shop.headers, json={
        "items": [{"product_id": pid, "quantity": 1, "unit_price": "90"}]})
    assert sold.status_code == 201, sold.text
    shop.issue("", ("Polo", "1", "10.00"))
    answer = shop.ask(topic=Topic.SALES)
    assert "S/ 100.00 en 2 ventas" in answer["answer"]
    assert {r["label"]: r["value"] for r in answer["rows"]} == {"Boletas": "1", "Emitido": "S/ 10.00", "En caja": "S/ 90.00"}


def test_who_can_ask_and_only_about_their_shop(client: TestClient, ear: FakeListener) -> None:
    shop = Shop(client, ear)
    shop.issue()
    other = Shop(client, ear, "otra", "20100070970")
    assert "no hay ventas" in other.ask(topic=Topic.SALES)["answer"]
    _, seller = _create_user(client, shop.headers, shop.id, "ana", "seller")
    for headers in (seller, other.headers, {}):
        res = client.post(f"{shop.url}/assistant/ask", headers=headers, data={"ready": "sales_today"})
        assert res.status_code in (401, 403)


def test_buttons_answer_without_the_ai_and_audio_reaches_it(client: TestClient, ear: FakeListener) -> None:
    shop = Shop(client, ear)
    url = f"{shop.url}/assistant/ask"
    for ready in ("sales_today", "sales_month", "top_month", "low_stock"):
        assert client.post(url, headers=shop.headers, data={"ready": ready}).status_code == 200
    assert ear.calls == []
    ear.question = Question(transcript="hola", topic=Topic.HELP)
    before = Question(topic=Topic.SALES).model_dump_json()
    res = client.post(url, headers=shop.headers, files={"audio": ("a", b"voz", "audio/mp4")}, data={"previous": before})
    assert res.json()["heard"] == "hola"
    assert ear.calls[0][0] == (b"voz", "audio/m4a") and ear.calls[0][3].topic == Topic.SALES
    assert client.post(url, headers=shop.headers, data={"previous": "{"}).status_code == 422
    assert client.post(url, headers=shop.headers, files={"audio": ("a", b"x", "text/html")}).status_code == 422


@pytest.mark.parametrize(("period", "start", "end"), [
    (Period.UNSAID, "2026-12-29", "2026-12-29"), (Period.THIS_WEEK, "2026-12-28", "2026-12-29"),
    (Period.LAST_WEEK, "2026-12-21", "2026-12-27"), (Period.LAST_MONTH, "2026-11-01", "2026-11-30"),
    (Period.DATES, "2026-12-29", "2026-12-29"),
])
def test_periods(period: Period, start: str, end: str) -> None:
    assert dates_of(Question(period=period), TODAY, Period.TODAY)[:2] == (date.fromisoformat(start), date.fromisoformat(end))


def test_dates_said() -> None:
    q = Question.model_validate({"period": "dates", "date_from": "2026-12-24", "date_to": ""})
    assert dates_of(q, TODAY, Period.TODAY) == (date(2026, 12, 24), date(2026, 12, 24), "El 24 de diciembre")
    assert TODAY - timedelta(days=5) == date(2026, 12, 24)


@pytest.mark.parametrize(("asked", "name", "same"), [
    ("jeans", "Jean azul talla 30", True), ("casacas de cuero", "Casaca cuero", True), ("jean rojo", "Jean azul", False),
    ("polo", "Polera", False), ("casaca negra", "Casaca cuero negro", True), ("camisa", "Camiseta", False), ("caasca", "Casaca", False),
    ("casacca", "Casaca", True), ("jean 30", "Jean 32", False), ("", "Jean", False), ("pantalones", "Pantalón drill", True),
])
def test_names(asked: str, name: str, same: bool) -> None:
    assert matches(asked, name) is same


def test_ai_answers_are_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def answer(result: object) -> None:
        def ask(prompt: str, *_: Any) -> object:
            seen.append(prompt)
            if isinstance(result, Exception):
                raise result
            return result
        monkeypatch.setattr(gemini_listener, "ask", ask)

    listener = gemini_listener.GeminiListener()
    answer({"transcript": "otra cosa", "topic": "sales", "period": "today", "date_from": "", "date_to": "x", "subject": ""})
    q = listener.understand(None, "¿cuánto vendí?", TODAY, Question(topic=Topic.STOCK, subject="jean"), ["Jean Pionier"])
    assert (q.transcript, q.topic, q.date_to) == ("¿cuánto vendí?", Topic.SALES, None)
    assert "Jean Pionier" in seen[0] and "martes" in seen[0] and '"subject":"jean"' in seen[0]
    for bad in ({"topic": "borrar"}, [], DictationFailedError(message="x")):
        answer(bad)
        with pytest.raises(gemini_listener.AssistantUnavailableError):
            listener.understand(None, "hola", TODAY, None, [])


def test_a_slow_ai_is_asked_once_more(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gemini_listener, "PATIENCE", 0.05)
    never, calls = threading.Event(), []

    def ask(*args: Any) -> object:
        calls.append(args[-1])
        if len(calls) == 1:
            never.wait(5)
        return {"topic": "help"}

    monkeypatch.setattr(gemini_listener, "ask", ask)
    began = time.monotonic()
    assert gemini_listener.GeminiListener().understand(None, "hola", TODAY, None, []).topic == Topic.HELP
    assert calls == [settings.gemini_model, settings.gemini_backup_model] and time.monotonic() - began < 2
    never.set()


def test_it_takes_her_to_a_screen(client: TestClient, ear: FakeListener) -> None:
    shop = Shop(client, ear)
    opened = shop.ask(topic=Topic.OPEN, screen=Screen.INVENTORY)
    assert (opened["answer"], opened["go"]) == ("Abro Inventario.", {"label": "Inventario", "href": "/inventory"})
    assert shop.ask(topic=Topic.ISSUE)["go"]["href"] == "/emitir"
    assert shop.ask(topic=Topic.ISSUE, screen=Screen.NEW_PURCHASE)["go"]["href"] == "/purchases/new"
    both = shop.ask(topic=Topic.SALES, screen=Screen.SALES)
    assert "no hay ventas" in both["answer"] and both["go"]["href"] == "/sales"
    assert shop.ask(topic=Topic.SALES)["go"] is None
    lost = shop.ask(topic=Topic.OPEN)
    assert lost["go"] is None and "Inventario" in lost["answer"]


def test_every_screen_has_an_address() -> None:
    assert set(SCREENS) == set(Screen) - {Screen.NONE}


def test_products_are_found_by_how_they_are_described(client: TestClient, ear: FakeListener) -> None:
    shop = Shop(client, ear)
    for sku, name, description, price in (
        ("C1", "Casaca Montana", "Cuero negro con capucha, talla M", "220"), ("C2", "Casaca Denver", "Drill azul talla L", "150"),
        ("J1", "Pionier 501", "Pantalón de mezclilla azul", "90"),
    ):
        res = client.post(f"{shop.url}/products", headers=shop.headers, json={
            "sku": sku, "name": name, "description": description, "unit_cost": "40", "unit_price": price})
        assert res.status_code == 201, res.text
    one = shop.ask(topic=Topic.PRODUCT, subject="casaca negra")
    assert one["answer"] == "Casaca Montana: cuesta S/ 220.00 y ya no queda."
    assert one["rows"][0] == {"label": "Descripción", "value": "Cuero negro con capucha, talla M"}
    assert "hay 2 productos" in shop.ask(topic=Topic.PRODUCT, subject="casacas")["answer"]
    assert "Pionier 501" in shop.ask(topic=Topic.PRODUCT, subject="jean", also=["pantalón mezclilla"])["answer"]
    assert "Casaca Denver" in shop.ask(topic=Topic.PRODUCT, subject="C2")["answer"]
    near = shop.ask(topic=Topic.PRODUCT, subject="casaca azul talla XS")["answer"]
    assert near.startswith("No encuentro exactamente") and "Casaca Denver" in near
    assert "No encuentro «zapatilla»" in shop.ask(topic=Topic.PRODUCT, subject="zapatilla")["answer"]
    assert "Tienes 3 productos" in shop.ask(topic=Topic.PRODUCT)["answer"]


def test_what_is_only_sold_through_emitir_has_a_price_too(client: TestClient, ear: FakeListener) -> None:
    shop = Shop(client, ear)
    shop.issue("", ("Chompa de alpaca roja", "2", "130.00"))
    found = shop.ask(topic=Topic.PRODUCT, subject="chompa roja")["answer"]
    assert "La última venta de Chompa de alpaca roja fue" in found and "a S/ 130.00 cada uno" in found
    shop.issue("", ("Chompa roja", "1", "90.00"))
    assert "entre S/ 90.00 y S/ 130.00" in shop.ask(topic=Topic.PRODUCT, subject="chompa")["answer"]
    other = shop.ask(topic=Topic.PRODUCT_SALES, subject="suéter", also=["chompa"])
    assert other["answer"].startswith("No encuentro ventas de «suéter». Lo más parecido") and len(other["rows"]) == 2
    assert "No sé cuántos quedan" in shop.ask(topic=Topic.STOCK, subject="chompa")["answer"]


def test_a_spanish_voice(client: TestClient, ear: FakeListener, monkeypatch: pytest.MonkeyPatch) -> None:
    shop = Shop(client, ear)
    url = f"{shop.url}/assistant/voice"
    monkeypatch.setattr(settings, "gemini_api_key", SecretStr("clave-secreta"))
    sent: list[Any] = []
    status = 200

    def post(where: str, **kwargs: Any) -> httpx.Response:
        sent.append(kwargs["json"])
        body = {"steps": [{"type": "model_output", "content": [{"type": "audio", "data": base64.b64encode(b"RIFFx").decode()}]}]}
        return httpx.Response(status, json=body if status == 200 else {}, request=httpx.Request("POST", where))

    monkeypatch.setattr(voice.httpx, "post", post)
    res = client.post(url, headers=shop.headers, json={"text": "Hoy vendiste 90 soles."})
    assert (res.status_code, res.content, res.headers["content-type"]) == (200, b"RIFFx", "audio/wav")
    assert sent[0]["store"] is False
    status = 429
    assert client.post(url, headers=shop.headers, json={"text": "Hola"}).status_code == 409
    assert client.post(url, headers=shop.headers, json={"text": "x" * 1000}).status_code == 422


def test_a_sale_said_anywhere_goes_to_the_form(client: TestClient, ear: FakeListener) -> None:
    shop = Shop(client, ear)
    said = shop.ask(topic=Topic.ISSUE, sale=True)
    assert (said["dictate"], said["go"]["href"]) == (True, "/emitir")
    assert shop.ask(topic=Topic.ISSUE)["dictate"] is False
    # Only a sale is written down, whatever else the AI marks.
    assert shop.ask(topic=Topic.SALES, sale=True)["dictate"] is False


def test_goods_that_came_are_located_and_nothing_is_added(client: TestClient, ear: FakeListener) -> None:
    shop = Shop(client, ear, "llega")
    for name in ("Jean azul", "Jean negro", "Polo blanco"):
        client.post(f"{shop.url}/products", headers=shop.headers, json={"name": name, "unit_price": "50", "initial_stock": 3})
    a = shop.ask(topic=Topic.RECEIVE, arrived=[
        {"subject": "jeans", "quantity": 20}, {"subject": "polos blancos", "quantity": 12}, {"subject": "casaca", "quantity": None}])
    assert [([o["name"] for o in x["options"]], x["quantity"]) for x in a["arrivals"]] == [
        (["Jean azul", "Jean negro"], 20), (["Polo blanco"], 12), ([], None)]
    assert a["go"]["href"] == "/inventory/llego"
    stock = client.get(f"{shop.url}/inventory/current-stock", headers=shop.headers).json()
    assert {x["quantity_on_hand"] for x in stock} == {3}
    assert "no está en tu inventario" in shop.ask(topic=Topic.RECEIVE, arrived=[{"subject": "casaca", "quantity": 2}])["answer"]
    assert shop.ask(topic=Topic.RECEIVE)["arrivals"] == []
    assert shop.ask(topic=Topic.RECEIVE, screen=Screen.NEW_PURCHASE)["go"]["href"] == "/purchases/new"


@pytest.mark.parametrize(("said", "kept"), [(12, 12), (12.0, 12), (1.5, None), (-3, None), (True, None), ("x", None), (10**9, None)])
def test_an_odd_quantity_is_asked_not_guessed(said: Any, kept: int | None) -> None:
    assert Question.model_validate({"topic": "receive", "arrived": [{"subject": "jean", "quantity": said}]}).arrived[0].quantity == kept
