# ruff: noqa: F811  (pytest fixtures imported from test_audit_fixes are re-bound as arguments)
"""«Me llegaron 20 jeans a 45»: the cost is kept, averaged, and never made up."""
from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.main import app as _app  # noqa: F401  (every table exists before the first test)
from app.modules.assistant.application.answers import Arrived
from app.modules.inventory.domain.costing import weighted_average_cost
from tests.test_audit_fixes import API, _register, client, db_factory  # noqa: F401


@pytest.mark.parametrize(("told", "cost"), [
    ({"quantity": 20, "paid": 45, "paid_for": "each"}, "45.00"),
    ({"quantity": 20, "paid": 900, "paid_for": "all"}, "45.00"),
    ({"quantity": 3, "paid": 100, "paid_for": "all"}, "33.33"),
    ({"quantity": 24, "paid": 240, "paid_for": "dozen"}, "20.00"),
    ({"quantity": None, "paid": 900, "paid_for": "all"}, None),
    ({"quantity": 20, "paid": None, "paid_for": "all"}, None),
    ({"quantity": 20, "paid": -5, "paid_for": "each"}, None),
    ({"quantity": 20, "paid": "45", "paid_for": "each"}, None),
    ({"quantity": 20, "paid": True, "paid_for": "each"}, None),
    ({"quantity": 20, "paid": 0.001, "paid_for": "each"}, None),
    ({"quantity": 20, "paid": 45, "paid_for": "raro"}, "45.00"),
])
def test_the_cost_of_each_one(told: dict[str, Any], cost: str | None) -> None:
    got = Arrived.model_validate({"subject": "jean", **told}).cost
    assert got == (None if cost is None else Decimal(cost))


def test_an_unknown_cost_is_not_averaged_as_zero() -> None:
    assert weighted_average_cost(20, Decimal("0"), 10, Decimal("45")) == Decimal("45.00")
    assert weighted_average_cost(20, Decimal("30"), 10, Decimal("45")) == Decimal("35.00")


def test_arrivals_keep_and_average_the_cost(client: TestClient) -> None:
    headers, cid, _ = _register(client, "k", "20123456786")
    url = f"{API}/companies/{cid}"

    def receive(request_id: str, **line: Any) -> str:
        res = client.post(f"{url}/inventory/arrivals", headers=headers, json={"request_id": request_id, "lines": [line]})
        assert res.status_code == 201, res.text
        return str(res.json()[0]["product_id"])

    def costs(product_id: str) -> tuple[str, str | None]:
        p = client.get(f"{url}/products/{product_id}", headers=headers).json()
        return p["unit_cost"], p["last_cost"]

    jean = receive(str(uuid4()), name="Jean azul", unit_price="118.00", quantity=20, unit_cost="45.00")
    assert costs(jean) == ("45.00", "45.00")
    receive(str(uuid4()), product_id=jean, quantity=20)  # not said: nothing changes
    assert costs(jean) == ("45.00", "45.00")
    same = str(uuid4())
    for _ in range(2):  # a double tap averages once
        receive(same, product_id=jean, quantity=40, unit_cost="55.00")
    assert costs(jean) == ("50.00", "55.00")

    polo = receive(str(uuid4()), name="Polo", unit_price="59.00", quantity=12)
    assert Decimal(costs(polo)[0]) == 0
    receive(str(uuid4()), product_id=polo, quantity=12, unit_cost="20.00")
    assert costs(polo) == ("20.00", "20.00")

    moves = client.get(f"{url}/inventory/movements", headers=headers, params={"reference_type": "arrival"}).json()
    assert sorted(m["unit_cost"] for m in moves if m["product_id"] == jean) == ["45.00", "45.00", "55.00"]
    bad = {"request_id": str(uuid4()), "lines": [{"product_id": jean, "quantity": 1, "unit_cost": "-1"}]}
    assert client.post(f"{url}/inventory/arrivals", headers=headers, json=bad).status_code == 422
