# ruff: noqa: F811  (pytest fixtures imported from test_audit_fixes are re-bound as arguments)
"""A product whose cost nobody wrote is not 100 % profit, and every screen measures profit alike."""
from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from app.main import app as _app  # noqa: F401  (every table exists before the first test)
from tests.test_audit_fixes import API, _create_user, _register, client, db_factory  # noqa: F401


def _shop(client: TestClient, costs: list[str]) -> tuple[dict[str, str], str, list[str]]:
    headers, cid, _ = _register(client, "g", "20123456786")
    ids = []
    for i, cost in enumerate(costs):
        res = client.post(
            f"{API}/companies/{cid}/products", headers=headers,
            json={"sku": f"G-{i}", "name": f"Prenda {i}", "unit_price": "118.00", "unit_cost": cost, "initial_stock": 10},
        )
        assert res.status_code == 201, res.text
        ids.append(res.json()["id"])
    return headers, cid, ids


def _sell(client: TestClient, headers: dict[str, str], cid: str, ids: list[str]) -> dict[str, Any]:
    res = client.post(
        f"{API}/companies/{cid}/sales-orders", headers=headers,
        json={"document_type": "nota_venta", "payment_method": "yape", "items": [{"product_id": i, "quantity": 1, "unit_price": "118.00"} for i in ids]},
    )
    assert res.status_code == 201, res.text
    return dict(res.json())


def _figures(client: TestClient, headers: dict[str, str], cid: str) -> tuple[Any, ...]:
    s = client.get(f"{API}/companies/{cid}/sales-orders/summary", headers=headers).json()
    d = client.get(f"{API}/companies/{cid}/dashboard/erp-summary", headers=headers).json()
    # Ventas and Reportes agree.
    assert (None if s["gross_margin"] is None else float(s["gross_margin"])) == d["gross_margin_30d"]
    assert s["units_without_cost"] == d["units_without_cost_30d"]
    return s["gross_margin"], s["margin_pct"], d["margin_pct_30d"], s["units_without_cost"]


def test_every_cost_known(client: TestClient) -> None:
    headers, cid, ids = _shop(client, ["60.00"])
    order = _sell(client, headers, cid, ids)
    assert (order["gross_margin"], order["units_without_cost"]) == ("40.00", 0)  # 118 is 100 without IGV
    assert _figures(client, headers, cid) == ("40.00", "40.00", 40.0, 0)


def test_no_cost_known(client: TestClient) -> None:
    headers, cid, ids = _shop(client, ["0"])
    order = _sell(client, headers, cid, ids)
    assert (order["gross_margin"], order["units_without_cost"]) == (None, 1)
    assert _figures(client, headers, cid) == (None, None, None, 1)


def test_only_the_known_ones_count(client: TestClient) -> None:
    headers, cid, ids = _shop(client, ["60.00", "0"])
    order = _sell(client, headers, cid, ids)
    assert (order["gross_margin"], order["cost_total"], order["units_without_cost"]) == ("40.00", "60.00", 1)
    assert _figures(client, headers, cid) == ("40.00", "40.00", 40.0, 1)


def test_no_sales_and_sellers(client: TestClient) -> None:
    headers, cid, ids = _shop(client, ["0"])
    assert _figures(client, headers, cid) == ("0.00", "0.00", None, 0)
    _, seller = _create_user(client, headers, cid, "cajero", "seller")
    assert _sell(client, seller, cid, ids)["units_without_cost"] == 0
