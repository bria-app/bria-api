"""A daily copy of the whole database, kept on a disk that is not the database's.

It is plain rows, so it needs no `pg_dump` and any version of Postgres can read it back:
`python scripts/restore_backup.py`. Each file is read again before it counts as a copy.
"""
from __future__ import annotations

import asyncio
import base64
import gzip
import json
import logging
import os
from collections.abc import Callable, Iterator
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import Table, func, insert, select, text, update
from sqlalchemy.engine import Connection, Engine

from app.config import settings
from app.shared.infrastructure.database import Base

logger = logging.getLogger(__name__)

LIMA = timezone(timedelta(hours=-5))
CHECK_EVERY_SECONDS = 30 * 60
KEEP = 30
BATCH = 200
PREFIX, SUFFIX = "bria-", ".jsonl.gz"

_WRITE: list[tuple[type, str, Callable[[Any], Any]]] = [
    (datetime, "t", lambda v: v.isoformat()), (date, "d", lambda v: v.isoformat()), (UUID, "u", str),
    (Decimal, "n", str), (bytes, "b", lambda v: base64.b64encode(v).decode()),
]
_READ: dict[str, Callable[[Any], Any]] = {
    "t": datetime.fromisoformat, "d": date.fromisoformat, "u": UUID, "n": Decimal, "b": base64.b64decode, "": lambda v: v,
}


def _write(value: Any) -> list[Any]:
    for kind, tag, convert in _WRITE:
        if isinstance(value, kind):
            return [tag, convert(value)]
    return ["", value]


def _tables() -> list[Table]:
    import app.bootstrap.routers  # noqa: F401  (registers every table)

    return list(Base.metadata.sorted_tables)


def _revision(connection: Connection) -> str:
    return str(connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one())


def dump(engine: Engine, path: Path) -> int:
    """Writes every row to `path`, all from the same instant. Returns how many."""
    unfinished = path.with_suffix(".tmp")
    total = 0
    with engine.connect() as connection:
        if engine.dialect.name == "postgresql":
            connection = connection.execution_options(isolation_level="REPEATABLE READ")
        with gzip.open(unfinished, "wt", encoding="utf-8") as out:
            out.write(json.dumps({"revision": _revision(connection)}) + "\n")
            for table in _tables():
                for row in connection.execution_options(yield_per=BATCH).execute(select(table)):
                    out.write(json.dumps([table.name, [_write(v) for v in row]], ensure_ascii=False) + "\n")
                    total += 1
            out.write(json.dumps({"rows": total}) + "\n")
    if sum(1 for _ in read(unfinished)) != total:
        raise ValueError("the copy does not read back")
    os.replace(unfinished, path)
    return total


def read(path: Path) -> Iterator[tuple[str, list[Any]]]:
    """Every row. Raises ValueError if the file is cut short."""
    count, promised = 0, None
    with gzip.open(path, "rt", encoding="utf-8") as lines:
        next(lines)
        for line in lines:
            item = json.loads(line)
            if isinstance(item, dict):
                promised = item["rows"]
                break
            count += 1
            yield item[0], [_READ[tag](value) for tag, value in item[1]]
    if promised != count:
        raise ValueError("the copy is incomplete")


def restore(engine: Engine, path: Path) -> int:
    """Into an empty database of the same version, all or nothing.

    Real issuing comes back switched off: comprobantes issued after the copy are not in it, so the
    owner has to check the last numbers in SUNAT first.
    """
    tables = {t.name: t for t in _tables()}
    with gzip.open(path, "rt", encoding="utf-8") as lines:
        revision = json.loads(next(lines))["revision"]
    total = 0
    with engine.begin() as connection:
        if _revision(connection) != revision:
            raise ValueError(f"the copy is from version {revision}: run «alembic upgrade {revision}» on the empty database first")
        if any(connection.execute(select(func.count()).select_from(t)).scalar_one() for t in tables.values()):
            raise ValueError("the database is not empty")
        # A row may point to another of its own table that comes later: those links go in at the end.
        links: list[tuple[Table, Any, dict[str, Any]]] = []
        for name, values in read(path):
            table = tables[name]
            row = dict(zip((c.name for c in table.columns), values, strict=True))
            own = {c.name: row[c.name] for c in table.columns if row[c.name] is not None
                   and any(k.column.table is table for k in c.foreign_keys)}
            connection.execute(insert(table).values({**row, **dict.fromkeys(own)}))
            if own:
                links.append((table, row["id"], row))  # whole: an update alone would stamp a new `updated_at`
            total += 1
        for table, row_id, row in links:
            connection.execute(update(table).where(table.c.id == row_id).values(row))
        connection.execute(update(tables["emission_credentials"]).values(live=False))
    return total


def folder() -> Path | None:
    return Path(settings.backup_dir) if settings.backup_dir.strip() else None


def copies() -> list[Path]:
    """Oldest first."""
    where = folder()
    return sorted(where.glob(f"{PREFIX}*{SUFFIX}")) if where and where.is_dir() else []


def last_copy() -> datetime | None:
    found = copies()
    return datetime.fromtimestamp(found[-1].stat().st_mtime, timezone.utc) if found else None


def back_up_today(engine: Engine) -> bool:
    """Once a day (Lima). Keeps the last `KEEP`. Whether it made one."""
    where = folder()
    if where is None:
        return False
    where.mkdir(parents=True, exist_ok=True)
    path = where / f"{PREFIX}{datetime.now(LIMA).date().isoformat()}{SUFFIX}"
    if path.exists():
        return False
    rows = dump(engine, path)
    logger.info("Daily copy of the database: %d rows, %d KB.", rows, path.stat().st_size // 1024)
    for old in copies()[:-KEEP]:
        old.unlink()
    return True


async def keep_backing_up(engine: Engine) -> None:
    while True:
        try:
            await asyncio.to_thread(back_up_today, engine)
        except Exception as error:  # noqa: BLE001  (the next round tries again)
            logger.error("The daily copy of the database failed: %s", type(error).__name__)
        await asyncio.sleep(CHECK_EVERY_SECONDS)
