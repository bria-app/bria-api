"""Ciphers the certificate and the SOL user with a key that lives outside the database.

A copy of the database alone (a backup, a leak) cannot issue: `EMISSION_SECRET_KEY` is only in
the server's settings. Several keys separated by commas allow changing it: the first one ciphers.
"""
from __future__ import annotations

import json

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from app.config import settings


def _keys() -> MultiFernet | None:
    values = [k.strip() for k in settings.emission_secret_key.get_secret_value().split(",") if k.strip()]
    try:
        return MultiFernet([Fernet(k) for k in values]) if values else None
    except ValueError:
        return None


def is_configured() -> bool:
    return _keys() is not None


def seal(values: dict[str, str]) -> bytes:
    keys = _keys()
    if keys is None:
        raise RuntimeError("EMISSION_SECRET_KEY is missing or is not a valid key")
    return keys.encrypt(json.dumps(values).encode())


def unseal(sealed: bytes) -> dict[str, str] | None:
    keys = _keys()
    try:
        return dict(json.loads(keys.decrypt(sealed))) if keys else None
    except (InvalidToken, ValueError):
        return None
