"""The words of one shop: brands and names the AI has never heard, and how she says them.

Nothing here guesses in silence. A word is replaced only when somebody taught it, or when it sounds
exactly like one the shop uses. When it only sounds alike, it is asked.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher

#: Brands sold in Peru, so it works from the first day. A shop's own always go first.
COMMON_BRANDS = (
    "Levi's", "Wrangler", "Lee", "Pionier", "Pieers", "Dunkelvolk", "Topitop", "Marquis", "Doo Australia", "Sybilla",
    "Basement", "John Holden", "Norton", "Index", "Exit", "Moixx", "Bugui", "Quiksilver", "Billabong", "Rip Curl", "Volcom",
    "Element", "Tommy Hilfiger", "Calvin Klein", "Guess", "Diesel", "Dockers", "Lacoste", "Columbia", "Caterpillar",
    "Adidas", "Nike", "Puma", "Reebok", "Umbro", "Fila", "Converse", "Vans", "New Balance", "Skechers", "Under Armour", "Zara",
)
#: What everybody calls clothes and their features: never taken for a brand said wrong.
_EVERYDAY = frozenset("""
abrigo ajustado algodon amarillo ancho arreglo azul bano basta beige bermuda bikini blanco blusa bolsa bolso bota boxer buzo
calcetin calzado calzon camisa camiseta camison capri capucha cartera casaca celeste chaleco chalina chaqueta chico chompa cinturon claro clasico
conjunto corbata corto crema crudo cuadros cuello cuero dama deportivo doble dorado drill enterizo entallado estampado falda floreado
gorra gorro grande gris guante hombre jean jogger lana largo leggin legging licra lila lino liso manga mediana mediano media minifalda
mochila morado mostaza mujer naranja negro nina nino oscuro oversize oxford palazo pantalon panty pequeno pijama pitillo plata plomo poleron
polera polo raya recto rojo ropa rosa rosado sandalia short skinny slim sueter talla tela terno top torero turquesa vestido
verde vino zapatilla zapato mom baggy cargo strech stretch de la el con para sin y
""".split())
ALIKE = 0.8
MAX_WORDS = 4


def plain(text: str) -> str:
    """Lower case, no accents, no apostrophes, single spaces."""
    text = unicodedata.normalize("NFD", text.lower().replace("'", "").replace("’", "").replace("`", ""))
    return " ".join("".join(c if c.isalnum() else " " for c in text if unicodedata.category(c) != "Mn").split())


_RULES = [(re.compile(a), b) for a, b in (
    (r"ph", "f"), (r"sch|sh", "ch"), (r"th", "t"), (r"ck", "k"), (r"qu(?=[ei])|q", "k"), (r"c(?=[eiy])", "s"), (r"c(?!h)", "k"),
    (r"x", "ks"), (r"z", "s"), (r"v", "b"), (r"w(?=r)", ""), (r"w", "u"), (r"ll|y(?=[aeiou])", "i"), (r"y", "i"),
    (r"g(?=[ei])", "j"), (r"gu(?=[ei])", "g"), (r"(?<!c)h", ""), (r"ee", "i"), (r"oo", "u"), (r"([a-z])\1+", r"\1"),
)]


def sound(text: str) -> str:
    """How it sounds in Spanish: «Quiksilver» and «quicksilver», «Zafhiro» and «safiro» are the same."""
    found = plain(text).replace(" ", "")
    for rule, by in _RULES:
        found = rule.sub(by, found)
    return found


def _alike(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


def is_everyday(text: str) -> bool:
    def common(w: str) -> bool:
        return w in _EVERYDAY or w.rstrip("s") in _EVERYDAY or w.removesuffix("es") in _EVERYDAY or w[:-1] + "o" in _EVERYDAY

    return all(common(w) or any(c.isdigit() for c in w) for w in plain(text).split())


@dataclass(frozen=True)
class Doubt:
    """«¿Dijiste Levi's?»: what was heard and what it may be."""

    heard: str
    meant: str


class Words:
    def __init__(self, own: Iterable[str], learned: Mapping[str, str], names: Sequence[str] = ()) -> None:
        """`own`: brands of this shop. `learned`: what was heard, in plain letters → what it means.
        `names`: its products, whose words are right as they are."""
        self._learned = {k: v for k, v in learned.items() if k}
        listed = dict.fromkeys([*(w.strip() for w in own if w.strip()), *self._learned.values()])
        self.own = list(listed)
        known = {plain(w) for w in self.own}
        self.common = [b for b in COMMON_BRANDS if plain(b) not in known]
        self._brands = known | {plain(b) for b in self.common}
        self._right = {w for n in names for w in plain(n).split()}
        self._sounds: dict[str, str] = {}
        for word in [*self.own, *self.common]:
            for key in (sound(word), sound(word.replace("ll", "l"))):  # «Billabong» is said «bilabong»
                if len(key) >= 4:
                    self._sounds.setdefault(key, word)

    @property
    def to_recognize(self) -> list[str]:
        """What the AI is told may be heard, this shop's first."""
        return [*self.own[:60], *self.common]

    @staticmethod
    def _spans(count: int) -> Iterable[tuple[int, int]]:
        for size in range(min(MAX_WORDS, count), 0, -1):
            for start in range(count - size + 1):
                yield start, start + size

    def _meaning(self, heard: str) -> str | None:
        key = plain(heard)
        if key in self._learned:
            return self._learned[key]
        settled = is_everyday(heard) or all(w in self._right for w in key.split())
        return None if settled and key not in self._brands else self._sounds.get(sound(heard))

    def fix(self, text: str) -> str:
        """The same text with the words this shop uses. Everything else is left as it was."""
        tokens = text.split()
        taken = [False] * len(tokens)
        for start, end in self._spans(len(tokens)):
            if any(taken[start:end]):
                continue
            meant = self._meaning(" ".join(tokens[start:end]))
            if meant:
                tokens[start:end] = [meant, *[""] * (end - start - 1)]
                taken[start:end] = [True] * (end - start)
        return " ".join(t for t in tokens if t)

    def doubt(self, text: str) -> Doubt | None:
        """A word that sounds almost like one of the brands, to ask about. One at most."""
        tokens = text.split()
        best: tuple[float, Doubt] | None = None
        for start, end in self._spans(len(tokens)):
            heard, said = " ".join(tokens[start:end]), sound(" ".join(tokens[start:end]))
            if len(said) < 4 or plain(heard) in self._brands or any(
                is_everyday(t) or plain(t) in self._right or plain(t) in self._brands for t in tokens[start:end]
            ):
                continue
            for key, word in self._sounds.items():
                if key[0] == said[0] and abs(len(key) - len(said)) <= 2:
                    score = _alike(said, key)
                    if score >= ALIKE and (best is None or score > best[0]):
                        best = (score, Doubt(heard, word))
        return best[1] if best else None


def _trimmed(tokens: list[str]) -> list[str]:
    while tokens and is_everyday(tokens[0]):
        tokens = tokens[1:]
    while tokens and is_everyday(tokens[-1]):
        tokens = tokens[:-1]
    return tokens


def lesson(heard: str, final: str) -> tuple[str, str] | None:
    """What a correction teaches: «polo peers» → «Polo Pieers» teaches «peers» → «Pieers».

    Only one stretch changed, and it sounds somewhat alike: «jean» → «casaca» is a change of mind.
    """
    a, b = heard.split(), final.split()
    while a and b and plain(a[0]) == plain(b[0]):
        a, b = a[1:], b[1:]
    while a and b and plain(a[-1]) == plain(b[-1]):
        a, b = a[:-1], b[:-1]
    # «sport» → «Spoort azul»: the colour was added, it is not part of the brand.
    a, b = _trimmed(a), _trimmed(b)
    was, meant = plain(" ".join(a)), " ".join(b).strip()
    if len(was) < 3 or len(plain(meant)) < 3 or len(a) > MAX_WORDS or len(b) > MAX_WORDS:
        return None
    if any(c.isdigit() for c in was + meant) or is_everyday(was) or is_everyday(meant):
        return None
    return (was, meant) if _alike(sound(was), sound(meant)) >= 0.5 else None
