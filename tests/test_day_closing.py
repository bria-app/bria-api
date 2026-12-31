# ruff: noqa: F811  (pytest fixtures imported from test_audit_fixes are re-bound as arguments)
"""«Cierre del día»: every sale counts once, by how it was paid, and the drawer adds up."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session, sessionmaker

from app.modules.assistant.application.answers import Screen, Topic
from app.modules.emission.application.dictation import CurrentDraft, Heard, build_draft
from app.modules.emission.infrastructure.persistence.models import ElectronicDocumentModel
from app.modules.sales.domain.services import lima_today
from tests.test_audit_fixes import _create_user, client, db_factory  # noqa: F401
from tests.test_emission_dictation import _heard
from tests.test_emission_products import Shop, shop  # noqa: F401


def _day(shop: Shop, day: str = "", headers: dict[str, str] | None = None) -> dict[str, Any]:
    res = shop.client.get(f"{shop.url}/day-closing", headers=headers or shop.headers, params={"day": day} if day else {})
    assert res.status_code == 200, res.text
    return dict(res.json())


def _close(shop: Shop, day: str = "", **count: str) -> Any:
    return shop.client.put(f"{shop.url}/day-closing/{day or lima_today()}", headers=shop.headers, json=count)


def _sell(shop: Shop, method: str, quantity: int = 1) -> dict[str, Any]:
    res = shop.client.post(f"{shop.url}/sales-orders", headers=shop.headers, json={
        "document_type": "nota_venta", "payment_method": method,
        "items": [{"product_id": shop.jean, "quantity": quantity, "unit_price": "118.00"}],
    })
    assert res.status_code == 201, res.text
    return dict(res.json())


def _paid(day: dict[str, Any]) -> dict[str, tuple[str, int]]:
    return {p["method"]: (p["total"], p["sales"]) for p in day["payments"]}


def test_each_sale_counts_once_by_how_it_was_paid(shop: Shop) -> None:
    assert (_day(shop)["total"], _day(shop)["sales"], _day(shop)["profit"]) == ("0.00", 0, "0.00")
    _sell(shop, "efectivo")
    _sell(shop, "yape")
    voided = _sell(shop, "efectivo")
    shop.client.post(f"{shop.url}/sales-orders/{voided['id']}/void", headers=shop.headers, json={"reason": "x"})
    shop.issue("1", payment_method="efectivo")  # takes the jean out of stock too: still one sale
    undone = shop.issue("1", payment_method="efectivo")
    assert undone["payment_method"] == "efectivo"
    res = shop.client.post(f"{shop.url}/electronic-documents/{undone['id']}/cancel", headers=shop.headers, json={"request_id": str(uuid4())})
    assert res.status_code == 201
    day = _day(shop)
    assert _paid(day) == {"efectivo": ("198.00", 2), "yape": ("118.00", 1)}
    assert (day["total"], day["sales"], day["cash_sales"], day["unsaid"], day["test_mode"]) == ("316.00", 3, "198.00", [], False)


def test_the_payment_can_be_said_later(shop: Shop) -> None:
    document = shop.issue("1")
    day = _day(shop)
    assert _paid(day) == {"": ("80.00", 1)} and [u["number"] for u in day["unsaid"]] == [document["number"]]
    url = f"{shop.url}/electronic-documents/{document['id']}/payment"
    assert shop.client.put(url, headers=shop.headers, json={"payment_method": "cheque"}).status_code == 422
    assert shop.client.put(url, headers=shop.headers, json={"payment_method": "yape"}).json()["payment_method"] == "yape"
    assert _paid(_day(shop)) == {"yape": ("80.00", 1)}
    _, seller = _create_user(shop.client, shop.headers, shop.id, "cajero", "seller")
    assert shop.client.put(url, headers=seller, json={"payment_method": "yape"}).status_code == 403


def test_the_drawer_adds_up(shop: Shop) -> None:
    _sell(shop, "efectivo", 2)
    closed = _close(shop, opening="50.00", withdrawn="30.00", counted="250.00", note=" falta \n sencillo ").json()["closing"]
    assert (closed["expected"], closed["difference"], closed["note"], closed["outdated"]) == ("256.00", "-6.00", "falta sencillo", False)
    _sell(shop, "yape")
    assert _day(shop)["closing"]["outdated"] is False
    _sell(shop, "efectivo")
    assert (_day(shop)["closing"]["outdated"], _day(shop)["closing"]["expected"]) == (True, "256.00")
    again = _close(shop, opening="50.00", withdrawn="30.00", counted="374.00").json()["closing"]
    assert (again["difference"], again["outdated"]) == ("0.00", False)


def test_days_do_not_mix(shop: Shop, db_factory: sessionmaker[Session]) -> None:
    yesterday = lima_today() - timedelta(days=1)
    document = shop.issue("1", payment_method="efectivo")
    # 23:30 in Lima is already the next day in UTC.
    late = datetime(yesterday.year, yesterday.month, yesterday.day, 23, 30, tzinfo=timezone(timedelta(hours=-5)))
    with db_factory() as db:
        db.execute(update(ElectronicDocumentModel).values(issued_at=late))
        db.commit()
    assert document["total"] == "80.00" and _day(shop)["sales"] == 0
    assert _day(shop, str(yesterday))["cash_sales"] == "80.00"
    _close(shop, str(yesterday), counted="80.00")
    assert _day(shop)["previous"] == {"day": str(yesterday), "counted": "80.00"} and _day(shop)["closing"] is None
    assert _close(shop, str(lima_today() + timedelta(days=1)), counted="1").status_code == 422
    assert _close(shop, counted="-1").status_code == 422


def test_profit_and_test_mode(shop: Shop) -> None:
    shop.client.patch(f"{shop.url}/products/{shop.jean}", headers=shop.headers, json={"unit_cost": "60.00"})
    _sell(shop, "yape")
    assert (_day(shop)["profit"], _day(shop)["units_without_cost"]) == ("40.00", 0)
    shop.issue("1", product=None)  # an arreglo: nobody knows what it cost
    assert (_day(shop)["profit"], _day(shop)["units_without_cost"]) == ("40.00", 1)
    shop.live = False  # back in test mode the real one is not counted
    assert (_day(shop)["sales"], _day(shop)["test_mode"]) == (1, False)
    shop.issue("1")
    assert (_day(shop)["sales"], _day(shop)["test_mode"], _day(shop)["profit"]) == (2, True, "47.80")


def test_only_for_this_shop_and_not_for_sellers(shop: Shop) -> None:
    from tests.test_stock_integrity import _shop

    theirs, their_url, _ = _shop(shop.client, "b", "20222222222")
    assert shop.client.get(f"{shop.url}/day-closing", headers=theirs).status_code == 403
    assert shop.client.put(f"{shop.url}/day-closing/{lima_today()}", headers=theirs, json={"counted": "1"}).status_code == 403
    _sell(shop, "yape")
    assert shop.client.get(f"{their_url}/day-closing", headers=theirs).json()["sales"] == 0
    _, seller = _create_user(shop.client, shop.headers, shop.id, "cajera", "seller")
    assert shop.client.get(f"{shop.url}/day-closing", headers=seller).status_code == 403


@pytest.mark.parametrize(("said", "kept"), [("yape", "yape"), ("efectivo", "efectivo"), ("unsaid", ""), ("cheque", ""), (None, "")])
def test_how_she_was_paid_can_be_dictated(said: Any, kept: str) -> None:
    line = {"description": "Jean", "quantity": 1, "amount": 90, "amount_is": "each"}
    assert build_draft(Heard.model_validate(_heard(lines=[line], payment=said))).payment == kept
    assert CurrentDraft.model_validate({"document_type": "boleta", "payment": "yape"}).payment == "yape"


def test_bria_opens_it() -> None:
    from app.modules.assistant.application.answers import SCREENS

    assert SCREENS[Screen.CLOSING].href == "/cierre" and Topic.OPEN
