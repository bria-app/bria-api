"""Emission module domain — enums."""
from __future__ import annotations

from enum import StrEnum


class Environment(StrEnum):
    """Where a comprobante is sent. Nothing issued in BETA has tax value."""

    BETA = "beta"
    PRODUCTION = "produccion"


class CancelReason(StrEnum):
    """SUNAT catalog 09, only the ones that undo the whole comprobante."""

    CANCELLED = "01"
    RETURNED = "06"


class EmissionStatus(StrEnum):
    PENDIENTE = "pendiente"  # saved and signed, without an answer from SUNAT yet: can be re-sent
    ACEPTADO = "aceptado"
    RECHAZADO = "rechazado"  # final: the number is used up and a new comprobante is needed
