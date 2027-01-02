# ruff: noqa: F811  (pytest fixtures imported from test_audit_fixes are re-bound as arguments)
"""«Inventariar»: scan, say what it is, review, and only then it is in the inventory."""
from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.modules.intake.application.voice import HeardItem, IntakeContext
from app.modules.intake.presentation.router import get_intake_listener
from tests.test_audit_fixes import API, _create_user, _register, client, db_factory  # noqa: F401

CODE = "7750001112223"


class FakeListener:
    def __init__(self) -> None:
        self.answer: dict[str, Any] = {}
        self.context = IntakeContext(categories={})

    def listen(self, audio: tuple[bytes, str] | None, context: IntakeContext) -> object:
        self.context = context
        return self.answer


class Shop:
    def __init__(self, client: TestClient, headers: dict[str, str], cid: str) -> None:
        self.c, self.h, self.cid, self.url = client, headers, cid, f"{API}/companies/{cid}"

    def call(self, method: str, path: str, expect: int = 200, **kw: Any) -> Any:
        res = self.c.request(method, f"{self.url}{path}", headers=self.h, **kw)
        assert res.status_code == expect, f"{method} {path}: {res.status_code} {res.text}"
        return res.json() if res.content else None

    def scan(self, code: str = CODE, scan_id: str = "") -> Any:
        return self.call("POST", "/intake/scan", json={"scan_id": scan_id or str(uuid4()), "barcode": code})["item"]

    def put(self, item_id: str = "", expect: int = 200, **item: Any) -> Any:
        return self.call("PUT", f"/intake/items/{item_id or uuid4()}", expect, json=item)

    def say(self, listener: FakeListener, last_id: str = "", **heard: Any) -> Any:
        listener.answer = {"transcript": "x", **heard}
        return self.call("POST", "/intake/dictation", data={"text": "x", **({"last_id": last_id} if last_id else {})})

    def save(self, expect: int = 200) -> Any:
        return self.call("POST", f"/intake/lists/{self.mine()['id']}/save", expect)

    def mine(self) -> Any:
        return self.call("GET", "/intake")["mine"]

    def products(self) -> list[dict[str, Any]]:
        return list(self.call("GET", "/products"))

    def stock(self, product_id: str) -> int:
        return int(self.call("GET", f"/inventory/current-stock/{product_id}")["quantity_on_hand"])


@pytest.fixture
def shop(client: TestClient) -> Shop:
    headers, cid, _ = _register(client, "i", "20123456786")
    return Shop(client, headers, cid)


@pytest.fixture
def listener() -> Any:
    fake = FakeListener()
    app.dependency_overrides[get_intake_listener] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_intake_listener, None)


def _field(field: str, value: str) -> dict[str, str]:
    return {"field": field, "value": value}


@pytest.mark.parametrize(("told", "cost"), [
    ({"cost": 35}, "35.00"), ({"cost": 240, "cost_for": "dozen"}, "20.00"), ({"cost": 100, "cost_for": "all", "quantity": 3}, "33.33"),
    ({"cost": 100, "cost_for": "all"}, None), ({"cost": -3}, None), ({"cost": "35"}, None), ({"cost": True}, None), ({}, None),
])
def test_the_cost_of_each_one(told: dict[str, Any], cost: str | None) -> None:
    got = HeardItem.model_validate(told).each_cost
    assert (None if got is None else f"{got:.2f}") == cost


def test_scan_say_review_save(shop: Shop, listener: FakeListener) -> None:
    assert shop.scan() is None and shop.mine()["items"] == []
    category = shop.call("POST", "/intake/categories", 201, json={"name": "Camisa", "fields": ["Talla", "Color", "Marca"]})
    heard = shop.say(listener, intent="items", items=[{
        "name": "camisa peers", "category": "camisas", "quantity": 2, "cost": 35, "price": 60,
        "fields": [_field("Color", "verde"), _field("Talla", "M"), _field("Marca", "peers"), _field("Inventado", "x")],
    }])
    draft = heard["items"][0]
    assert draft["name"] == "Camisa Pieers" and draft["category_id"] == category["id"]
    assert draft["attributes"] == {"color": "verde", "talla": "M", "marca": "Pieers"}
    assert (draft["quantity"], draft["unit_cost"], draft["unit_price"]) == (2, "35.00", "60.00")
    assert shop.mine()["items"] == [], "nothing is stored by speaking"

    fields = {k: draft[k] for k in ("name", "quantity", "unit_cost", "unit_price", "category_id", "attributes", "group_id")}
    for _ in range(2):  # a repeated request is the same garment
        item = shop.put(draft["id"], barcode=CODE, **fields)
    assert item["full_name"] == "Camisa Pieers verde talla M" and len(shop.mine()["items"]) == 1
    twice = str(uuid4())
    for _ in range(2):
        assert shop.scan(scan_id=twice)["quantity"] == 3
    assert shop.products() == [], "counting does not touch the inventory"

    done = shop.say(listener, draft["id"], intent="change", items=[{"quantity": 12}])
    assert done["kind"] == "change" and done["items"][0]["id"] == draft["id"] and done["items"][0]["quantity"] == 12
    assert listener.context.last and listener.context.last["talla"] == "M"
    same = shop.say(listener, draft["id"], intent="same", items=[{"fields": [_field("Talla", "L")], "quantity": 3}])["items"][0]
    assert same["id"] != draft["id"] and same["group_id"] == draft["id"] and same["attributes"]["talla"] == "L" and same["unit_price"] == "60.00"
    shop.put(same["id"], **{k: same[k] for k in fields})

    list_id = shop.mine()["id"]
    for _ in range(2):  # a double tap saves once
        assert shop.call("POST", f"/intake/lists/{list_id}/save") == {"units": 6}
    made = {p["name"]: p for p in shop.products()}
    assert set(made) == {"Camisa Pieers verde talla M", "Camisa Pieers verde talla L"}
    m = made["Camisa Pieers verde talla M"]
    assert shop.stock(m["id"]) == 3 and m["barcode"] == CODE and m["unit_cost"] == "35.00" and m["category_id"] == category["id"]
    assert shop.mine() is None
    shop.put(draft["id"], 409, name="Otra")

    again = shop.scan()  # known by now
    assert again["product_id"] == m["id"] and again["quantity"] == 1
    assert shop.scan(made["Camisa Pieers verde talla L"]["sku"])["full_name"].endswith("talla L"), "bria's own code works as one"
    assert shop.scan(m["sku"])["id"] == again["id"]
    other = shop.say(listener, again["id"], intent="same", items=[{"fields": [_field("Talla", "XL")]}])["items"][0]
    assert (other["name"], other["unit_price"], other["group_id"]) == ("Camisa Pieers", "60.00", draft["id"]), "copied from one in stock"
    shop.put(other["id"], **{k: other[k] for k in fields})
    shop.save()
    assert shop.stock(m["id"]) == 5 and "Camisa Pieers verde talla XL" in {p["name"] for p in shop.products()}


def test_a_kind_of_garment_asks_for_its_own_fields(shop: Shop, listener: FakeListener) -> None:
    seen = shop.call("GET", "/intake")
    assert "blusa" in {t["id"] for t in seen["templates"]}
    draft = shop.say(listener, intent="items", items=[{"name": "blusa", "category": "Blusa", "fields": [_field("Tela", "Lino")]}])["items"][0]
    assert draft["template"] == "blusa" and draft["attributes"] == {"tela": "lino"} and draft["category_id"] is None
    shop.call("POST", "/intake/categories", 201, json={"name": "Polo", "fields": ["Talla", "Color"]})
    blouse = shop.call("POST", "/intake/categories", 201, json={"name": "Blusa", "fields": ["Talla", "Color", "Tela"]})
    assert [f["label"] for f in blouse["fields"]] == ["Talla", "Color", "Tela"]
    assert shop.call("POST", "/intake/categories", 201, json={"name": "blusas", "fields": ["Talla"]})["id"] == blouse["id"]

    asked = shop.say(listener, intent="new_field", field_category="blusas", field_label="tipo de cuello")["new_field"]
    assert asked == {"category_id": blouse["id"], "category": "Blusa", "label": "Tipo de cuello"}
    shop.call("POST", f"/intake/categories/{blouse['id']}/fields", 201, json={"label": asked["label"]})
    shop.call("POST", f"/intake/categories/{uuid4()}/fields", 404, json={"label": "x"})
    kinds = {c["name"]: [f["label"] for f in c["fields"]] for c in shop.call("GET", "/intake")["categories"]}
    assert kinds == {"Polo": ["Talla", "Color"], "Blusa": ["Talla", "Color", "Tela", "Tipo de cuello"]}


def _kinds(shop: Shop) -> dict[str, list[str]]:
    return {c["name"]: [f["label"] for f in c["fields"]] for c in shop.call("GET", "/intake")["categories"]}


def test_a_kind_of_garment_is_edited_whole(shop: Shop) -> None:
    def layout(*fields: dict[str, Any], name: str = "Blusa") -> dict[str, Any]:
        return {"name": name, "layout": list(fields)}

    polo = shop.call("POST", "/intake/categories", 201, json={"name": "Polo", "fields": ["Talla", "Color"]})
    size, colour = ({"key": f["key"], "label": f["label"]} for f in polo["fields"])
    sleeve = {"label": "Manga", "type": "select", "options": ["Corta", "Larga", "Corta"]}
    blouse = shop.call("POST", "/intake/categories", 201, json=layout(size, sleeve, colour, {"label": "Tela", "required": True}))
    assert [(f["label"], f["type"], f["options"], f["required"]) for f in blouse["fields"]] == [
        ("Talla", "text", [], False), ("Manga", "select", ["Corta", "Larga"], False), ("Color", "text", [], False), ("Tela", "text", [], True)]
    shop.call("POST", "/intake/categories", 409, json=layout(name="blusas"))
    url = f"/intake/categories/{blouse['id']}"
    shop.put(name="Blusa", category_id=blouse["id"], attributes={"tela": "Lino", "manga": "Corta"})
    assert shop.save() == {"units": 1}

    # Renamed, reordered, and without «Manga» nor «Color»: the other kind keeps its own.
    cloth = {"key": "tela", "label": "Material"}
    done = shop.call("PUT", url, json=layout(cloth, size, name="Blusa de dama"))
    assert [(f["key"], f["label"], f["required"]) for f in done["fields"]] == [("tela", "Material", False), ("talla", "Talla", False)]
    assert _kinds(shop) == {"Blusa de dama": ["Material", "Talla"], "Polo": ["Talla", "Color"]}
    assert shop.call("GET", "/intake")["fields"] == [], "what was taken out is not asked of every garment"
    assert shop.products()[0]["custom_attributes"] == {"tela": "Lino", "manga": "Corta"}, "what was written stays"

    listed = shop.call("PUT", url, json=layout(cloth | {"type": "select", "options": ["Lino", "Seda"]}, size, name="Blusa de dama"))["fields"][0]
    assert (listed["key"], listed["type"], listed["options"]) == ("tela", "select", ["Lino", "Seda"])
    assert shop.call("PUT", url, json=layout(cloth | {"type": "text"}, size))["fields"][0]["type"] == "text"

    # «Tela» again is another field, and «Manga» comes back as it was.
    again = shop.call("PUT", url, json=layout(cloth, {"label": "Tela"}, {"label": "manga"}))["fields"]
    assert [(f["key"], f["label"]) for f in again] == [("tela", "Material"), ("tela_2", "Tela"), ("manga", "Manga")]
    assert again[2]["options"] == ["Corta", "Larga"] and "Manga" not in _kinds(shop)["Polo"]

    for status, body in (
        (409, layout(cloth, name="polos")), (409, layout({"key": "talla", "label": "Color"})), (404, layout({"key": "nada", "label": "X"})),
        (422, layout({"label": "Cuello"}, {"label": "cuello"})), (422, layout({"label": "Cuello", "type": "select"})),
        (409, layout({"label": "Color", "type": "number"})), (422, layout(name=" ")),
    ):
        shop.call("PUT", url, status, json=body)
    assert _kinds(shop) == {"Blusa": ["Material", "Tela", "Manga"], "Polo": ["Talla", "Color"]}, "a refused change leaves nothing behind"


def test_a_field_of_every_garment_stays(shop: Shop) -> None:
    shop.call("POST", "/custom-fields", 201, json={"entity": "product", "label": "Temporada"})
    polo = shop.call("POST", "/intake/categories", 201, json={"name": "Polo", "fields": ["Talla"]})
    assert {f["label"]: f["everywhere"] for f in polo["fields"]} == {"Temporada": True, "Talla": False}
    assert [f["label"] for f in shop.call("PUT", f"/intake/categories/{polo['id']}", json={"name": "Polo", "layout": []})["fields"]] == ["Temporada"]
    shop.call("POST", "/intake/categories", 201, json={"name": "Jean", "fields": []})
    assert _kinds(shop) == {"Jean": ["Temporada"], "Polo": ["Temporada"]}


def test_only_an_empty_kind_is_removed(shop: Shop) -> None:
    polo, jean = (shop.call("POST", "/intake/categories", 201, json={"name": n, "fields": ["Talla", n]}) for n in ("Polo", "Jean"))
    shop.put(name="Polo", category_id=polo["id"])
    shop.save()
    shop.call("DELETE", f"/intake/categories/{polo['id']}", 409)
    pending = shop.put(name="Jean", category_id=jean["id"])
    shop.call("DELETE", f"/intake/categories/{jean['id']}", 204)
    seen = shop.call("GET", "/intake")
    assert _kinds(shop) == {"Polo": ["Talla", "Polo"]} and seen["fields"] == []
    assert seen["mine"]["items"][0]["id"] == pending["id"] and seen["mine"]["items"][0]["category_id"] is None
    shop.call("DELETE", f"/intake/categories/{jean['id']}", 404)


def test_what_is_missing_blocks_saving(shop: Shop) -> None:
    cat = shop.call("POST", "/intake/categories", 201, json={"name": "Blusa", "fields": ["Talla"]})
    field = shop.call("GET", "/custom-fields?entity=product")[0]
    shop.call("PATCH", f"/custom-fields/{field['id']}", json={"is_required": True})
    item = shop.put(name="Blusa", category_id=cat["id"])
    assert item["missing"] == ["Talla"]
    shop.save(422)
    shop.put(item["id"], name="", category_id=cat["id"], attributes={"talla": "S"})
    shop.save(422)
    assert shop.products() == []
    shop.put(item["id"], name="Blusa", category_id=cat["id"], attributes={"talla": "S"}, quantity=2)
    assert shop.save() == {"units": 2}


def test_a_code_is_never_repeated(shop: Shop) -> None:
    first = shop.put(name="Polo", barcode=CODE)
    shop.put(name="Jean", barcode=CODE, expect=409)
    shop.save()
    shop.put(name="Jean", barcode=CODE, expect=409)
    assert shop.scan()["product_id"] and first["barcode"] == CODE


def test_what_each_seller_may_do(shop: Shop, client: TestClient) -> None:
    user_id, headers = _create_user(client, shop.h, shop.cid, "vendedora", "seller")
    seller = Shop(client, headers, shop.cid)

    def allow(*permissions: str) -> None:
        shop.call("PATCH", f"/users/{user_id}", json={"permissions": list(permissions)})

    seller.call("GET", "/intake", 403)
    seller.call("GET", "/suppliers", 403)
    allow("take_stock")
    seen = seller.call("GET", "/intake")
    assert not (seen["can_save"] or seen["can_see_costs"] or seen["can_see_suppliers"] or seen["can_manage"])
    item = seller.put(name="Polo", quantity=4, unit_cost="20.00", unit_price="40.00")
    assert item["unit_cost"] is None
    list_id = seller.mine()["id"]
    seller.call("POST", f"/intake/lists/{list_id}/save", 403)
    seller.call("POST", "/intake/categories", 403, json={"name": "Polo", "fields": []})
    seller.call("PUT", f"/intake/categories/{uuid4()}", 403, json={"name": "Polo", "layout": []})
    seller.call("DELETE", f"/intake/categories/{uuid4()}", 403)
    seller.call("PUT", "/intake/supplier", 403, json={"supplier_id": None})
    seller.call("PATCH", f"/users/{user_id}", 403, json={"permissions": ["save_stock"]})
    assert seller.call("POST", f"/intake/lists/{list_id}/send")["status"] == "waiting"
    seller.put(item["id"], 409, name="Polo", quantity=400)

    waiting = shop.call("GET", "/intake")["waiting"]
    assert [(w["id"], w["by"], w["units"]) for w in waiting] == [(list_id, "vendedora", 4)]
    assert waiting[0]["items"][0]["unit_cost"] is None, "nobody said a cost that counts"
    shop.put(item["id"], name="Polo", quantity=5, unit_cost="20.00", unit_price="40.00")
    shop.call("POST", f"/intake/lists/{list_id}/save")
    product = seller.products()[0]
    assert shop.stock(product["id"]) == 5 and product["unit_cost"] is None
    allow("see_costs", "see_suppliers", "save_stock")
    assert seller.products()[0]["unit_cost"] == "20.00"
    seller.call("GET", "/suppliers")
    seller.call("POST", "/suppliers", 403, json={"name": "x"})
    seller.put(name="Gorra")
    assert seller.save() == {"units": 1}


def test_suppliers_and_discarding(shop: Shop) -> None:
    supplier = shop.call("POST", "/suppliers", 201, json={"ruc": "20123456786", "business_name": "Gamarra SAC"})
    shop.call("PUT", "/intake/supplier", 204, json={"supplier_id": supplier["id"]})
    shop.call("PUT", "/intake/supplier", 404, json={"supplier_id": str(uuid4())})
    mine = shop.mine()
    assert mine["supplier_id"] == supplier["id"]
    shop.save(422)
    item = shop.put(name="Polo")
    shop.call("DELETE", f"/intake/items/{item['id']}", 204)
    shop.put(name="Jean")
    shop.call("DELETE", f"/intake/lists/{mine['id']}", 204)
    assert shop.mine() is None and shop.products() == []


def test_strange_answers_do_not_break_it(shop: Shop, listener: FakeListener) -> None:
    for heard in ({}, {"intent": "other"}, {"intent": "items", "items": []}, {"intent": "items", "items": [{"name": "  "}]},
                  {"intent": "change", "items": [{"quantity": 3}]}, {"intent": "new_field", "field_category": "nada", "field_label": "x"}):
        assert shop.say(listener, **heard)["kind"] == "none"
    odd = shop.say(listener, intent="items", items=[{"name": "Polo\x00 azul", "quantity": -2, "price": 1e300, "cost": None}])["items"][0]
    assert (odd["name"], odd["quantity"], odd["unit_price"]) == ("Polo azul", 1, None)
    listener.answer = {"intent": "raro"}
    shop.call("POST", "/intake/dictation", 409, data={"text": "x"})
    shop.call("POST", "/intake/dictation", 422, data={"text": " "})
