# ruff: noqa: F811  (pytest fixtures imported from test_audit_fixes are re-bound as arguments)
"""The words of a shop: recognised by how they sound, taught by correcting, never guessed."""
from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.modules.emission.application.dictation import DictationContext
from app.modules.emission.presentation.router import get_interpreter
from app.modules.vocabulary.domain.words import COMMON_BRANDS, Words, lesson, sound
from tests.test_audit_fixes import API, _create_user, _register, client, db_factory  # noqa: F401
from tests.test_emission_dictation import _heard

WORDS = Words(["Kosiuko", "Zafhiro"], {"tomi": "Tommy Hilfiger"}, ["Jean azul", "Casaca Lebisa"])


@pytest.mark.parametrize(("heard", "fixed"), [
    ("Polo peers", "Polo Pieers"), ("bermuda quicksilver", "bermuda Quiksilver"), ("polo bilabong", "polo Billabong"),
    ("pantalón du australia negro", "pantalón Doo Australia negro"), ("Jean safiro talla 30", "Jean Zafhiro talla 30"),
    ("jean levis", "jean Levi's"), ("polo tomi azul", "polo Tommy Hilfiger azul"), ("Jean Levi's", "Jean Levi's"),
    ("Casaca negra", "Casaca negra"), ("vestido rosa de lino", "vestido rosa de lino"), ("jean Rumichaca", "jean Rumichaca"),
    ("casaca lebisa", "casaca lebisa"), ("", ""), ("basta de pantalón", "basta de pantalón"),
])
def test_only_what_sounds_the_same_is_written_right(heard: str, fixed: str) -> None:
    assert WORDS.fix(heard) == fixed


def test_what_sounds_almost_the_same_is_asked() -> None:
    doubt = WORDS.doubt("blusa marqui azul")
    assert doubt and (doubt.heard, doubt.meant) == ("marqui", "Marquis")
    for clear in ("blusa Marquis", "casaca negra talla 30", "polo manga larga", "jean", "chompa de alpaca", "arreglo de cierre"):
        assert WORDS.doubt(clear) is None, clear


def test_no_everyday_word_sounds_like_a_common_brand() -> None:
    from app.modules.vocabulary.domain.words import _EVERYDAY

    words = Words([], {})
    changed = {w: words.fix(w) for w in _EVERYDAY if words.fix(w) != w}
    assert changed == {} and not [w for w in _EVERYDAY if words.doubt(w)]
    assert len({sound(b) for b in COMMON_BRANDS}) == len(COMMON_BRANDS)


@pytest.mark.parametrize(("heard", "final", "taught"), [
    ("Polo peers", "Polo Pieers", ("peers", "Pieers")), ("polo lebais azul", "Polo Levi's azul", ("lebais", "Levi's")),
    ("coisuc", "Kosiuko", ("coisuc", "Kosiuko")), ("polo esport", "polo Spoort azul", ("esport", "Spoort")),
    ("jean azul", "jean negro", None), ("jean", "casaca", None), ("jean 30", "jean 32", None), ("polo", "polo Nike", None),
    ("polo Adidas", "polo Nike", None), ("polo", "", None), ("polo peers", "polo peers", None),
])
def test_what_a_correction_teaches(heard: str, final: str, taught: tuple[str, str] | None) -> None:
    assert lesson(heard, final) == taught


class FakeInterpreter:
    def __init__(self, **heard: Any) -> None:
        self.heard, self.context = heard, DictationContext()

    def interpret(self, audio: bytes, mime_type: str, context: DictationContext) -> object:
        self.context = context
        return _heard(**self.heard)


def _line(description: str) -> dict[str, Any]:
    return {"description": description, "quantity": 1, "amount": 90, "amount_is": "each"}


def test_teach_learn_and_forget(client: TestClient) -> None:
    headers, cid, _ = _register(client, "v", "20123456786")
    url = f"{API}/companies/{cid}"
    fake = FakeInterpreter(lines=[_line("Jean rumi chaca"), _line("blusa marqui")])
    app.dependency_overrides[get_interpreter] = lambda: fake

    def dictate() -> list[dict[str, Any]]:
        res = client.post(f"{url}/electronic-documents/dictation", headers=headers, data={"text": "x"})
        assert res.status_code == 200, res.text
        return list(res.json()["lines"])

    first = dictate()
    assert first[0]["description"] == "Jean rumi chaca" and first[1]["maybe"] == {"heard": "marqui", "meant": "Marquis"}
    learned = client.post(f"{url}/vocabulary/learn", headers=headers, json={"corrections": [
        {"heard": "Jean rumi chaca", "final": "Jean Rumichaka"}, {"heard": "blusa marqui", "final": "camisa marqui"}]}).json()
    assert [(w["heard"], w["meant"]) for w in learned] == [("rumi chaca", "Rumichaka")]
    assert dictate()[0]["description"] == "Jean Rumichaka" and fake.context.brands[0] == "Rumichaka"

    kept = client.post(f"{url}/vocabulary", headers=headers, json={"meant": "Bella  Luna"}).json()
    assert (kept["meant"], kept["heard"]) == ("Bella Luna", "")
    client.post(f"{url}/vocabulary", headers=headers, json={"meant": "Rumichaca", "heard": "Rumi Chaca"})  # the last one wins
    words = client.get(f"{url}/vocabulary", headers=headers).json()
    assert [(w["meant"], w["heard"]) for w in words["words"]] == [("Bella Luna", ""), ("Rumichaca", "rumi chaca")]
    assert client.delete(f"{url}/vocabulary/{words['words'][1]['id']}", headers=headers).status_code == 204
    assert dictate()[0]["description"] == "Jean rumi chaca"
    assert client.post(f"{url}/vocabulary", headers=headers, json={"meant": " ' "}).status_code == 422
    _, seller = _create_user(client, headers, cid, "cajero", "seller")
    assert client.get(f"{url}/vocabulary", headers=seller).status_code == 403


def test_the_brands_of_the_inventory_are_known_by_themselves(client: TestClient) -> None:
    headers, cid, _ = _register(client, "m", "20123456786")
    url = f"{API}/companies/{cid}"
    field = client.post(f"{url}/custom-fields", headers=headers, json={"entity": "product", "label": "Marca", "field_type": "text"})
    assert field.status_code == 201, field.text
    for name, brand in (("Jean A", "Kosiuko"), ("Jean B", "Kosiuko"), ("Polo C", "Bella Luna")):
        res = client.post(f"{url}/products", headers=headers, json={
            "name": name, "unit_price": "90", "custom_attributes": {field.json()["key"]: brand}})
        assert res.status_code == 201, res.text
    assert client.get(f"{url}/vocabulary", headers=headers).json()["from_inventory"] == ["Kosiuko", "Bella Luna"]
    other, other_id, _ = _register(client, "n", "20222222222")
    assert client.get(f"{API}/companies/{other_id}/vocabulary", headers=other).json()["from_inventory"] == []


def test_levis_finds_levis() -> None:
    from app.shared.domain.text_search import matches

    assert matches("jean levis", "Jean Levi's azul") and matches("Levi’s", "levis")
