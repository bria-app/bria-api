"""Slows down password guessing.

Kept in memory on purpose: the API runs as one process, so nothing is stored about who tried to
sign in. Running several processes would need a shared store. A restart only forgets the count.
"""
from __future__ import annotations

import math
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from threading import Lock

from app.shared.domain.errors import TooManyAttemptsError

WINDOW_SECONDS = 15 * 60
#: Wrong passwords for one account from one connection.
PER_ACCOUNT_AND_IP = 5
#: For one account from anywhere. Higher, so a stranger cannot easily lock the owner out.
PER_ACCOUNT = 30
#: From one connection against any account: a shop or a mobile network shares its address.
PER_IP = 100
MAX_KEYS = 20_000

Key = tuple[str, ...]


class AttemptLimiter:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = Lock()
        self._failures: dict[Key, list[float]] = {}

    @contextmanager
    def attempt(self, account: str, ip: str, wrong: str = "una contraseña incorrecta") -> Generator[None, None, None]:
        """Wraps one password check. It counts as failed until it ends well, so many requests at
        the same time cannot slip through before the first one is answered."""
        account = account[:254]
        own: Key = ("account+ip", account, ip)
        limits = {own: PER_ACCOUNT_AND_IP, ("account", account): PER_ACCOUNT, ("ip", ip): PER_IP}
        now = self._clock()
        with self._lock:
            wait = 0.0
            for key, limit in limits.items():
                recent = [t for t in self._failures.get(key, []) if now - t < WINDOW_SECONDS]
                if recent:
                    self._failures[key] = recent
                else:
                    self._failures.pop(key, None)
                if len(recent) >= limit:
                    wait = max(wait, recent[-limit] + WINDOW_SECONDS - now)
            if wait > 0:
                minutes = math.ceil(wait / 60)
                raise TooManyAttemptsError(
                    f"Demasiados intentos con {wrong}. Espera {minutes} "
                    f"{'minuto' if minutes == 1 else 'minutos'} e inténtalo de nuevo.",
                    retry_after=math.ceil(wait),
                )
            if len(self._failures) + len(limits) > MAX_KEYS:
                self._make_room(now)
            for key in limits:
                self._failures.setdefault(key, []).append(now)
        yield
        with self._lock:  # right password: this connection starts over, the rest keeps its count
            self._failures.pop(own, None)
            for key in limits:
                times = self._failures.get(key, [])
                if now in times:
                    times.remove(now)
                if not times:
                    self._failures.pop(key, None)

    def _make_room(self, now: float) -> None:
        kept = {k: t for k, t in self._failures.items() if t and now - t[-1] < WINDOW_SECONDS}
        newest = sorted(kept.items(), key=lambda item: item[1][-1])[-MAX_KEYS // 2 :]
        self._failures = dict(newest)

    def reset(self) -> None:
        with self._lock:
            self._failures.clear()
