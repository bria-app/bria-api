"""Amount in words, as printed on every Peruvian comprobante."""
from __future__ import annotations

import re
from decimal import Decimal

_UNITS = (
    "", "UNO", "DOS", "TRES", "CUATRO", "CINCO", "SEIS", "SIETE", "OCHO", "NUEVE", "DIEZ", "ONCE",
    "DOCE", "TRECE", "CATORCE", "QUINCE", "DIECISÉIS", "DIECISIETE", "DIECIOCHO", "DIECINUEVE",
    "VEINTE", "VEINTIUNO", "VEINTIDÓS", "VEINTITRÉS", "VEINTICUATRO", "VEINTICINCO", "VEINTISÉIS",
    "VEINTISIETE", "VEINTIOCHO", "VEINTINUEVE",
)
_TENS = ("", "", "", "TREINTA", "CUARENTA", "CINCUENTA", "SESENTA", "SETENTA", "OCHENTA", "NOVENTA")
_HUNDREDS = (
    "", "CIENTO", "DOSCIENTOS", "TRESCIENTOS", "CUATROCIENTOS", "QUINIENTOS", "SEISCIENTOS",
    "SETECIENTOS", "OCHOCIENTOS", "NOVECIENTOS",
)


def _below_1000(n: int) -> str:
    if n == 100:
        return "CIEN"
    hundreds, rest = divmod(n, 100)
    if rest < 30:
        tail = _UNITS[rest]
    else:
        ten, unit = divmod(rest, 10)
        tail = _TENS[ten] + (f" Y {_UNITS[unit]}" if unit else "")
    return " ".join(part for part in (_HUNDREDS[hundreds], tail) if part)


def _short(words: str) -> str:
    """«uno» shortens before a noun: «veintiún mil», «treinta y un mil»."""
    return re.sub(r"UNO$", "UN", re.sub(r"VEINTIUNO$", "VEINTIÚN", words))


def amount_in_words(amount: Decimal) -> str:
    soles, cents = divmod(int((amount * 100).to_integral_value()), 100)
    millions, rest = divmod(soles, 1_000_000)
    thousands, units = divmod(rest, 1000)
    parts = []
    if millions:
        parts.append("UN MILLÓN" if millions == 1 else f"{_short(_below_1000(millions))} MILLONES")
    if thousands:
        parts.append("MIL" if thousands == 1 else f"{_short(_below_1000(thousands))} MIL")
    if units:
        parts.append(_below_1000(units))
    return f"{' '.join(parts) or 'CERO'} CON {cents:02d}/100 SOLES"
