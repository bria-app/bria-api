# ruff: noqa: F811  (pytest fixtures imported from test_audit_fixes are re-bound as arguments)
"""«Emitir» with products of the inventory: optional, only for real, and undone when it must be."""
from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

import app.main  # noqa: F401
from app.modules.emission.application.dictation import CurrentDraft, Heard, build_draft
from app.modules.emission.application.products import ShopProduct
from app.modules.emission.domain.enums import EmissionStatus
from app.modules.emission.domain.ports import Activation, SunatAnswer
from app.modules.emission.infrastructure.guard import get_guard
from app.modules.emission.presentation.router import get_activation, get_sunat
from app.modules.sales.infrastructure.persistence.models import SaleModel
from tests.test_audit_fixes import client, db_factory  # noqa: F401
from tests.test_emission import _body
from tests.test_emission_dictation import _heard
from tests.test_stock_integrity import _product, _shop


class FakeSunat:
    def __init__(self) -> None:
        self.status = EmissionStatus.ACEPTADO

    def sign(self, _: Any) -> tuple[bytes, str]:
        return b"<x/>", "h"

    def send(self, _: Any) -> SunatAnswer:
        return SunatAnswer(self.status, "0", "ok")


class Shop:
    def __init__(self, client: TestClient, factory: sessionmaker[Session]) -> None:
        from datetime import datetime, timedelta, timezone

        self.client, self.factory, self.sunat = client, factory, FakeSunat()
        self.headers, self.url, self.id = _shop(client)
        self.jean = _product(client, self.headers, self.url, name="Jean azul", initial_stock=5)
        overrides = app.main.app.dependency_overrides
        overrides[get_sunat] = lambda: self.sunat
        overrides[get_activation] = lambda: Activation("c", datetime.now(timezone.utc) + timedelta(days=9), "", self.live)
        overrides[get_guard] = lambda: SimpleNamespace(check=lambda *_: None)  # the key has its own tests
        self.live = True

    def issue(self, quantity: str = "2", product: str | None = "", **more: Any) -> dict[str, Any]:
        line = {"description": "Jean azul", "quantity": quantity, "unit_price": "80.00"}
        if product is not None:
            line["product_id"] = product or self.jean
        res = self.client.post(f"{self.url}/electronic-documents", headers=self.headers, json=_body(
            environment="produccion" if self.live else "beta", lines=[line], request_id=str(uuid4()), **more))
        assert res.status_code == 201, res.text
        return dict(res.json())

    @property
    def stock(self) -> int:
        return int(self.client.get(f"{self.url}/inventory/current-stock/{self.jean}", headers=self.headers).json()["quantity_on_hand"])

    @property
    def sold(self) -> list[tuple[int, Decimal]]:
        with self.factory() as db:
            return [(s.quantity, s.total_amount) for s in db.execute(select(SaleModel).where(SaleModel.company_id == UUID(self.id))).scalars()]


@pytest.fixture()
def shop(client: TestClient, db_factory: sessionmaker[Session]) -> Shop:
    return Shop(client, db_factory)


def test_a_real_one_takes_the_units_out_and_counts_as_demand(shop: Shop) -> None:
    assert shop.issue()["lines"][0]["product_id"] == shop.jean
    assert (shop.stock, shop.sold) == (3, [(2, Decimal("160.00"))])


def test_free_text_and_test_mode_never_touch_the_inventory(shop: Shop) -> None:
    shop.issue(product=None)
    shop.live = False
    shop.issue()
    assert (shop.stock, shop.sold) == (5, [])


def test_a_short_count_never_stops_the_sale_nor_goes_below_zero(shop: Shop) -> None:
    shop.issue("8")
    assert (shop.stock, [n for n, _ in shop.sold]) == (0, [8])
    shop.issue("1")
    assert shop.stock == 0


def test_a_rejected_one_gives_the_units_back(shop: Shop) -> None:
    shop.sunat.status = EmissionStatus.RECHAZADO
    shop.issue()
    assert (shop.stock, shop.sold) == (5, [])


def test_pending_then_rejected_gives_them_back_once(shop: Shop) -> None:
    shop.sunat.status = EmissionStatus.PENDIENTE
    d = shop.issue()
    assert shop.stock == 3
    shop.sunat.status = EmissionStatus.RECHAZADO
    for _ in range(2):
        shop.client.post(f"{shop.url}/electronic-documents/{d['id']}/send", headers=shop.headers)
    assert (shop.stock, shop.sold) == (5, [])


def test_a_credit_note_gives_back_only_what_went_out_once_accepted(shop: Shop) -> None:
    d = shop.issue("8")
    shop.sunat.status = EmissionStatus.PENDIENTE
    cancel = f"{shop.url}/electronic-documents/{d['id']}/cancel"
    note = shop.client.post(cancel, headers=shop.headers, json={"request_id": str(uuid4()), "reason": "06"}).json()
    assert shop.stock == 0
    shop.sunat.status = EmissionStatus.ACEPTADO
    shop.client.post(f"{shop.url}/electronic-documents/{note['id']}/send", headers=shop.headers)
    assert (shop.stock, shop.sold) == (5, [])


def test_half_a_garment_is_refused(shop: Shop) -> None:
    line = {"description": "Jean azul", "quantity": "1.5", "unit_price": "80", "product_id": shop.jean}
    res = shop.client.post(f"{shop.url}/electronic-documents", headers=shop.headers, json=_body(environment="produccion", lines=[line]))
    assert res.status_code == 422
    assert "cantidad entera" in res.json()["message"]


def test_bria_counts_it_once(shop: Shop) -> None:
    from app.modules.assistant.presentation.router import AskBria
    from app.modules.assistant.application.answers import Question, Topic
    from app.modules.assistant.infrastructure.reader import SqlShopReader
    from app.modules.emission.domain.enums import Environment
    from datetime import datetime
    from app.modules.emission.infrastructure.sunat.ubl import LIMA

    shop.issue()
    with shop.factory() as db:
        answer = AskBria(SqlShopReader(db, Environment.PRODUCTION)).execute(UUID(shop.id), Question(topic=Topic.SALES), datetime.now(LIMA).date())
    assert "S/ 160.00 en 1 venta" in answer.answer


# --- what is dictated ----------------------------------------------------------------
def _p(name: str, price: str = "90", stock: int = 4, text: str = "") -> ShopProduct:
    return ShopProduct(uuid4(), name, Decimal(price), stock, f"{name} {text}")


def _said(description: str, amount: Any = None, quantity: Any = 2) -> Heard:
    return Heard.model_validate(_heard(lines=[{"description": description, "quantity": quantity, "amount": amount, "amount_is": "each"}]))


def test_a_dictated_product_brings_its_price() -> None:
    jean = _p("Jean azul", text="Pionier 30")
    line = (draft := build_draft(_said("jeans azules talla 30"), catalog=[jean, _p("Polo")])).lines[0]
    assert (line.unit_price, line.product and line.product.id, line.options, draft.doubts) == ("90.00", jean.id, [], [])
    assert build_draft(_said("jean azul", 75), catalog=[jean]).lines[0].unit_price == "75.00"  # what she says is the price


def test_several_alike_are_asked_and_the_exact_name_wins() -> None:
    plain, blue, black = _p("Jean"), _p("Jean azul", stock=1), _p("Jean negro", stock=9)
    draft = build_draft(_said("jean clasico"), catalog=[blue, black])
    assert (draft.lines[0].product, draft.lines[0].options) == (None, [])
    line = (draft := build_draft(_said("jean"), catalog=[blue, black])).lines[0]
    assert (line.product, [o.id for o in line.options], line.unit_price, draft.doubts) == (None, [black.id, blue.id], "", [])
    settled = build_draft(_said("jean"), catalog=[plain, blue, black]).lines[0].product
    assert settled and settled.id == plain.id


def test_without_inventory_it_works_as_always() -> None:
    draft = build_draft(_said("jean azul"))
    assert (draft.lines[0].product, draft.lines[0].unit_price, len(draft.doubts)) == (None, "", 1)
    assert build_draft(_said("talla 30"), catalog=[_p("Jean 30")]).lines[0].product is None


def test_a_correction_keeps_the_product_already_picked() -> None:
    blue, black = _p("Jean azul"), _p("Jean negro")
    current = CurrentDraft.model_validate({"document_type": "boleta", "lines": [
        {"description": "Jean", "quantity": "1", "unit_price": "90", "product_id": str(black.id)}]})
    kept = build_draft(_said("Jean", 90), current, catalog=[blue, black]).lines[0].product
    assert kept and kept.id == black.id
    only_customer = build_draft(Heard.model_validate(_heard(lines=[])), current, catalog=[blue, black]).lines[0].product
    assert only_customer and only_customer.id == black.id
