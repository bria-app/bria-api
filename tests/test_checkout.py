# ruff: noqa: F811  (pytest fixtures imported from other tests are re-bound as arguments)
"""The till sells, charges and issues in one step: one sale, one comprobante, counted once."""
from __future__ import annotations

import io
import re
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from lxml import etree

from app.modules.emission.domain.enums import EmissionStatus
from app.modules.emission.domain.ports import SunatAnswer
from tests.test_audit_fixes import API, _create_user, _register, client, db_factory  # noqa: F401
from tests.test_emission import RUC, FakeSunat, sunat  # noqa: F401

REJECTED = SunatAnswer(EmissionStatus.RECHAZADO, "2800", "Dato incorrecto")
WAITING = SunatAnswer(EmissionStatus.PENDIENTE, "", "SUNAT no responde")


class Till:
    def __init__(self, client: TestClient, headers: dict[str, str], cid: str) -> None:
        self.c, self.h, self.cid, self.url = client, headers, cid, f"{API}/companies/{cid}"
        self.product = ""

    def call(self, method: str, path: str, expect: int = 200, **kw: Any) -> Any:
        res = self.c.request(method, f"{self.url}{path}", headers=self.h, **kw)
        assert res.status_code == expect, f"{method} {path}: {res.status_code} {res.text}"
        return res.json() if res.content else None

    def sell(self, expect: int = 201, quantity: int = 1, price: str = "90.00", discount: str = "0", **changes: Any) -> Any:
        return self.call("POST", "/sales-orders", expect, json={
            "items": [{"product_id": self.product, "quantity": quantity, "unit_price": price, "discount": discount}],
            "request_id": str(uuid4()), "emit": {"environment": "beta"}, **changes,
        })

    def stock(self) -> int:
        return int(self.call("GET", f"/inventory/current-stock/{self.product}")["quantity_on_hand"])

    def today(self) -> Any:
        return self.call("GET", "/day-closing")


@pytest.fixture
def till(client: TestClient, sunat: FakeSunat) -> Till:
    headers, cid, _ = _register(client, "caja", RUC)
    shop = Till(client, headers, cid)
    shop.product = shop.call("POST", "/products", 201, json={"sku": "J1", "name": "Jean azul", "unit_cost": "40.00", "unit_price": "90.00"})["id"]
    shop.call("POST", "/inventory/movements", 201, json={"product_id": shop.product, "movement_type": "inbound", "quantity": 10, "reason": "inicio"})
    return shop


def _amounts(xml: bytes, tag: str) -> list[str]:
    return [str(x) for x in etree.fromstring(xml).xpath(f"//*[local-name()='{tag}']/text()")]


def test_one_step_one_sale_one_boleta(till: Till, sunat: FakeSunat) -> None:
    request = str(uuid4())
    sold = [till.sell(quantity=2, request_id=request, amount_received="200.00") for _ in range(2)]
    assert sold[0]["id"] == sold[1]["id"] and len(sunat.sent) == 1, "a double tap sells and issues once"
    order = sold[0]
    assert (order["document_number"], order["comprobante"]["status"], order["change"]) == ("BP01-1", "aceptado", "20.00")
    assert till.stock() == 8 and order["comprobante"]["share_token"] and order["invoice_id"] is None
    row = till.call("GET", "/sales-orders?q=BP01-1")
    assert row["total"] == 1 and row["items"][0]["comprobante"]["id"] == order["comprobante"]["id"]
    day = till.today()
    assert (day["total"], day["sales"], day["cash_sales"]) == ("180.00", 1, "180.00"), "counted once"
    assert till.call("GET", "/electronic-documents")[0]["number"] == "BP01-1"
    till.call("PUT", f"/electronic-documents/{order['comprobante']['id']}/payment", 422, json={"payment_method": "yape"})


def test_paid_in_two_ways(till: Till) -> None:
    both = [{"method": "efectivo", "amount": "50.00"}, {"method": "yape", "amount": "40.00"}]
    order = till.sell(payments=both, amount_received="100.00")
    assert (order["payment_method"], order["change"]) == ("mixto", "50.00")
    till.sell(payments=[{"method": "plin", "amount": "90.00"}])
    day = till.today()
    assert {p["method"]: p["total"] for p in day["payments"]} == {"efectivo": "50.00", "yape": "40.00", "plin": "90.00"}
    assert (day["total"], day["sales"], day["cash_sales"]) == ("180.00", 2, "50.00")
    summary = till.call("GET", "/sales-orders/summary")
    assert {p["payment_method"]: p["total"] for p in summary["by_payment_method"]} == {"plin": "90.00", "efectivo": "50.00", "yape": "40.00"}
    for wrong in (
        {"payments": [both[0]]}, {"payments": [both[0], both[0]]}, {"payment_method": "mixto"},
        {"payments": [{"method": "mixto", "amount": "90.00"}]}, {"payments": both, "amount_received": "40.00"},
    ):
        till.sell(422, **wrong)
    assert till.stock() == 8


def test_a_discount_reaches_sunat_and_the_paper(till: Till, sunat: FakeSunat) -> None:
    order = till.sell(quantity=3, price="25.00", discount="10.00", payments=[{"method": "efectivo", "amount": "40.00"}, {"method": "yape", "amount": "25.00"}])
    xml = sunat.sent[0]
    base, off = float(_amounts(xml, "LineExtensionAmount")[0]), float(_amounts(xml, "Amount")[0])
    unit = float(_amounts(xml, "PriceAmount")[1])
    assert order["total"] == "65.00" and _amounts(xml, "PayableAmount") == ["65.00"]
    assert abs(unit * 3 - off - base) < 0.01 and _amounts(xml, "AllowanceChargeReasonCode") == ["00"]
    assert abs(float(_amounts(xml, "PriceAmount")[0]) * 3 - 65) < 0.01, "what each one ended up costing"
    url = f"{till.url}/electronic-documents/{order['comprobante']['id']}/pdf"
    for paper, points in ((80, 226.77), (58, 164.41)):
        pdf = till.c.get(url, headers=till.h, params={"width": paper})
        box = re.search(rb"MediaBox \[ 0 0 ([\d.]+)", pdf.content)
        assert pdf.status_code == 200 and box and abs(float(box.group(1)) - points) < 0.1
    assert till.c.get(url, headers=till.h, params={"width": 70}).status_code == 422
    assert io.BytesIO(pdf.content).read(5) == b"%PDF-"


def test_what_cannot_be_issued_is_not_sold(till: Till, sunat: FakeSunat) -> None:
    till.sell(409, emit={"environment": "produccion"})
    till.sell(422, document_type="factura")
    till.sell(422, quantity=8)  # S/ 720 without DNI
    till.sell(422, discount="90.00")
    assert till.stock() == 10 and sunat.sent == [] and till.today()["sales"] == 0


def test_sunat_down_the_sale_is_done(till: Till, sunat: FakeSunat) -> None:
    sunat.answers = [WAITING]
    order = till.sell()
    assert order["comprobante"]["status"] == "pendiente" and order["status"] == "completed" and till.stock() == 9


def test_rejected_the_sale_stands_and_takes_another_boleta(till: Till, sunat: FakeSunat) -> None:
    sunat.answers = [REJECTED]
    order = till.sell()
    assert order["comprobante"]["status"] == "rechazado" and order["status"] == "completed" and till.stock() == 9
    body = {"request_id": str(uuid4()), "environment": "beta", "client_doc_type": "dni", "client_doc_number": "12345678", "client_name": "Rosa"}
    fixed = [till.call("POST", f"/sales-orders/{order['id']}/comprobante", 201, json=body) for _ in range(2)][1]
    assert (fixed["document_number"], fixed["comprobante"]["status"], fixed["client_name"]) == ("BP01-2", "aceptado", "Rosa")
    till.call("POST", f"/sales-orders/{order['id']}/comprobante", 201, json=body | {"request_id": str(uuid4())})
    assert len(sunat.sent) == 2 and till.stock() == 9 and till.today()["total"] == "90.00"


def test_undoing_the_boleta_undoes_the_sale_once(till: Till) -> None:
    order = till.sell(quantity=2)
    void = f"/sales-orders/{order['id']}/void"
    assert "BP01-1" in till.call("POST", void, 422)["message"]
    document = f"/electronic-documents/{order['comprobante']['id']}/cancel"
    note = till.call("POST", document, 201, json={"request_id": str(uuid4()), "reason": "06"})
    assert note["number"] == "BPN1-1"
    seen = till.call("GET", f"/sales-orders/{order['id']}")
    assert seen["status"] == "voided" and "BPN1-1" in seen["notes"] and len(seen["lines"]) == 1 and till.stock() == 10
    till.call("POST", void, 422)
    assert till.stock() == 10 and till.today()["sales"] == 0


def test_a_nota_de_venta_may_get_its_boleta_later(till: Till, sunat: FakeSunat) -> None:
    order = till.sell(document_type="nota_venta")
    assert order["comprobante"] is None and order["document_number"].startswith("NV-") and sunat.sent == []
    later = till.call("POST", f"/sales-orders/{order['id']}/comprobante", 201, json={"request_id": str(uuid4()), "environment": "beta"})
    assert (later["document_type"], later["document_number"]) == ("boleta", "BP01-1") and till.stock() == 9
    other = till.sell(document_type="nota_venta")
    till.call("POST", f"/sales-orders/{other['id']}/void")
    till.call("POST", f"/sales-orders/{other['id']}/comprobante", 422, json={"request_id": str(uuid4()), "environment": "beta"})


def test_a_seller_issues_only_with_permission(till: Till, client: TestClient, sunat: FakeSunat) -> None:
    user_id, headers = _create_user(client, till.h, till.cid, "vendedora", "seller")
    seller = Till(client, headers, till.cid)
    seller.product = till.product
    seller.sell(403)
    seller.sell(document_type="nota_venta")
    seller.call("GET", "/electronic-documents/setup", 403)
    till.call("PATCH", f"/users/{user_id}", json={"permissions": ["issue_documents"]})
    mine = seller.sell()
    assert mine["comprobante"]["status"] == "aceptado" and mine["cost_total"] is None
    seller.call("GET", "/electronic-documents/setup")
    assert seller.c.get(f"{seller.url}/electronic-documents/{mine['comprobante']['id']}/pdf", headers=seller.h).status_code == 200
    for method, path in (
        ("GET", ""), ("GET", "/activation"), ("GET", "/backup?year=2027&month=1"), ("POST", ""),
        ("POST", f"/{mine['comprobante']['id']}/cancel"), ("PUT", "/activation/pin"),
    ):
        seller.call(method, f"/electronic-documents{path}", 403, json={})
    theirs = till.sell(document_type="nota_venta")
    seller.call("POST", f"/sales-orders/{theirs['id']}/comprobante", 404, json={"request_id": str(uuid4()), "environment": "beta"})


def test_the_old_till_keeps_working(till: Till, sunat: FakeSunat) -> None:
    order = till.sell(emit=None)
    assert order["document_number"] == "B001-00000001" and order["comprobante"] is None and sunat.sent == []
