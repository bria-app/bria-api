"""Finds things by the words people use for them, as they are said or typed."""
from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from difflib import SequenceMatcher
from typing import Protocol, TypeVar


def words(text: str) -> list[str]:
    """Without accents, capitals or plurals: «Jeans Azules» and «jean azul» are the same."""
    plain = unicodedata.normalize("NFD", text.lower().replace("'", "").replace("’", ""))
    plain = "".join(c if c.isalnum() else " " for c in plain if unicodedata.category(c) != "Mn")
    return [_singular(w) for w in plain.split() if w not in _FILLER]


#: Alone they do not say which product it is.
VAGUE = {"talla", "color", "modelo", "marca", "tipo", "producto", "prenda", "ropa"}
_FILLER = {"de", "del", "la", "el", "los", "las", "para", "con", "en", "y", "un", "una", "senor", "senora", "don", "dona"}


def _singular(word: str) -> str:
    if len(word) > 4 and word.endswith("es") and word[-3] not in "aeiou":
        return word[:-2]
    return word[:-1] if len(word) > 3 and word.endswith("s") else word


def matches(asked: str, name: str) -> bool:
    wanted, there = words(asked), words(name)
    return bool(wanted) and all(said_in(w, there) for w in wanted)


def _stem(word: str) -> str:
    return word[:-1] if len(word) > 3 and word[-1] in "ao" else word  # negro, negra


def said_in(word: str, there: list[str]) -> bool:
    return any(
        t == word or _stem(t) == _stem(word) or (len(word) > 3 and t.startswith(word))
        # A letter heard or typed wrong. Never in numbers: size 30 is not size 32.
        or (len(word) > 4 and word.isalpha() and t[0] == word[0] and SequenceMatcher(None, word, t).ratio() >= 0.86)
        for t in there
    )


class Named(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def text(self) -> str: ...


N = TypeVar("N", bound=Named)


def find_named(said: str, items: Sequence[N]) -> list[N]:
    """What `said` can be: the one called exactly that, or every one that has all its words."""
    wanted = [w for w in words(said) if w not in VAGUE]
    if not any(w.isalpha() for w in wanted):  # «talla 30» alone says no product
        return []
    exact = [x for x in items if sorted(words(x.name)) == sorted(words(said))]
    return exact or [x for x in items if matches(" ".join(wanted), x.text or x.name)]
