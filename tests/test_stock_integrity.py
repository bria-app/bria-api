# ruff: noqa: F811  (pytest fixtures imported from test_audit_fixes are re-bound as arguments)
"""What must never bend the stock or the demand: other companies, voided tickets, one-off mistakes."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any
from uuid import UUID

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

import app.main  # noqa: F401
from app.modules.data_preparation.infrastructure.erp_source import ErpDataSource
from tests.test_audit_fixes import API, _register, client, db_factory  # noqa: F401


def _shop(client: TestClient, suffix: str = "a", ruc: str = "20123456786") -> tuple[dict[str, str], str, str]:
    headers, company_id, _ = _register(client, suffix, ruc)
    return headers, f"{API}/companies/{company_id}", company_id


def _product(client: TestClient, headers: dict[str, str], url: str, **data: Any) -> str:
    res = client.post(f"{url}/products", headers=headers, json={"name": "Jean", "unit_price": "90", "initial_stock": 10, **data})
    assert res.status_code == 201, res.text
    return str(res.json()["id"])


def test_another_company_cannot_move_my_stock(client: TestClient) -> None:
    mine, my_url, _ = _shop(client)
    jean = _product(client, mine, my_url)
    theirs, their_url, _ = _shop(client, "b", "20222222222")
    res = client.post(f"{their_url}/inventory/movements", headers=theirs, json={"product_id": jean, "movement_type": "outbound", "quantity": 9})
    assert res.status_code == 404
    assert client.get(f"{my_url}/inventory/current-stock/{jean}", headers=mine).json()["quantity_on_hand"] == 10
    assert client.get(f"{my_url}/inventory/current-stock", headers=mine).json()[0]["quantity_on_hand"] == 10


def test_a_movement_cannot_take_out_more_than_there_is(client: TestClient) -> None:
    mine, url, _ = _shop(client)
    jean = _product(client, mine, url)
    body = {"product_id": jean, "movement_type": "outbound", "quantity": 11}
    assert client.post(f"{url}/inventory/movements", headers=mine, json=body).status_code >= 400
    assert client.post(f"{url}/inventory/movements", headers=mine, json={**body, "quantity": 10}).status_code == 201


def test_voided_tickets_are_not_demand(client: TestClient, db_factory: sessionmaker[Session]) -> None:
    mine, url, company_id = _shop(client)
    jean = _product(client, mine, url)
    ids = [client.post(f"{url}/sales-orders", headers=mine, json={
        "items": [{"product_id": jean, "quantity": n, "unit_price": 90}], "document_type": "nota_venta",
        "client_doc_type": "none", "payment_method": "efectivo",
    }).json()["id"] for n in (2, 5)]
    assert client.post(f"{url}/sales-orders/{ids[1]}/void", headers=mine, json={}).status_code == 200
    company, product, today = UUID(company_id), UUID(jean), date.today()
    with db_factory() as db:
        source = ErpDataSource(db)
        history = source.load_histories(company, list(source.products_by_ids(company, [product]).values()), today + timedelta(days=1))[0]
        assert (sum(history.sales.values()), history.sales_count) == (2, 1)
        by_day = source.sales_by_day(company, [product], today - timedelta(days=3), today + timedelta(days=3))
        assert sum(by_day[product].values()) == 2
    assert client.get(f"{url}/inventory/overview", headers=mine).json()["items"][0]["units_sold_30d"] == 2


def test_goods_that_came_are_added_once_and_new_ones_created(client: TestClient) -> None:
    mine, url, _ = _shop(client)
    jean = _product(client, mine, url)
    body = {"request_id": "6f1c1c5e-0000-4000-8000-000000000001", "lines": [
        {"product_id": jean, "quantity": 20}, {"name": "Polo blanco", "unit_price": "35.00", "barcode": "7750001", "quantity": 12},
    ]}
    first = client.post(f"{url}/inventory/arrivals", headers=mine, json=body)
    assert first.status_code == 201, first.text
    assert [(x["name"], x["added"], x["stock"]) for x in first.json()] == [("Jean", 20, 30), ("Polo blanco", 12, 12)]
    again = client.post(f"{url}/inventory/arrivals", headers=mine, json=body).json()
    assert sorted(x["stock"] for x in again) == [12, 30]
    assert client.get(f"{url}/sales-orders/lookup?code=7750001", headers=mine).json()["stock_on_hand"] == 12


def test_an_arrival_is_all_or_nothing_and_only_of_this_shop(client: TestClient) -> None:
    mine, url, _ = _shop(client)
    jean = _product(client, mine, url)
    theirs, their_url, _ = _shop(client, "b", "20222222222")
    foreign = _product(client, theirs, their_url)
    body = {"request_id": "6f1c1c5e-0000-4000-8000-000000000002", "lines": [{"product_id": jean, "quantity": 5}, {"product_id": foreign, "quantity": 5}]}
    assert client.post(f"{url}/inventory/arrivals", headers=mine, json=body).status_code == 404
    assert client.get(f"{url}/inventory/current-stock/{jean}", headers=mine).json()["quantity_on_hand"] == 10
    assert client.post(f"{url}/inventory/arrivals", headers=mine, json={**body, "lines": [{"quantity": 5}]}).status_code == 422
