"""What each kind of garment usually needs. A start, not a rule: the shop keeps, removes or adds fields."""
from __future__ import annotations

from dataclasses import dataclass

SIZE, COLOR, BRAND = "Talla", "Color", "Marca"
BASIC = (SIZE, COLOR, BRAND)
#: Keys of what is described with everyday words.
DESCRIPTIVE = frozenset({"color", "tela", "manga", "corte", "largo", "material"})


@dataclass(frozen=True)
class Template:
    id: str
    name: str
    fields: tuple[str, ...]


TEMPLATES = {t.id: t for t in (
    Template("polo", "Polo", BASIC),
    Template("camisa", "Camisa", (*BASIC, "Manga", "Tela")),
    Template("blusa", "Blusa", (*BASIC, "Tela", "Manga", "Modelo")),
    Template("pantalon", "Pantalón", (*BASIC, "Tela", "Corte")),
    Template("jean", "Jean", (*BASIC, "Corte")),
    Template("falda", "Falda", (*BASIC, "Largo")),
    Template("vestido", "Vestido", (*BASIC, "Tela", "Largo")),
    Template("casaca", "Casaca", (*BASIC, "Material")),
    Template("chompa", "Chompa", (*BASIC, "Material")),
    Template("short", "Short", BASIC),
    Template("zapatilla", "Zapatilla", BASIC),
)}
