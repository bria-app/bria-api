"""Emission module domain — enums."""
from __future__ import annotations

from enum import StrEnum


class Environment(StrEnum):
    """Where a comprobante is sent. Only SUNAT's BETA exists for now: nothing issued there has
    tax value. The production value is added together with the real certificate handling."""

    BETA = "beta"


class EmissionStatus(StrEnum):
    PENDIENTE = "pendiente"  # saved and signed, without an answer from SUNAT yet: can be re-sent
    ACEPTADO = "aceptado"
    RECHAZADO = "rechazado"  # final: the number is used up and a new comprobante is needed
