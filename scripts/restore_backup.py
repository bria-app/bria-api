"""Puts a daily copy back into an EMPTY database (DATABASE_URL), already migrated with alembic.

    python scripts/restore_backup.py /backups/bria-2026-12-29.jsonl.gz

It refuses to touch a database that has any data, and leaves real issuing switched off.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.shared.infrastructure.backup import restore  # noqa: E402
from app.shared.infrastructure.database.database import engine  # noqa: E402

if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    try:
        print(f"{restore(engine, Path(sys.argv[1]))} filas recuperadas. La emisión real quedó apagada.")
    except ValueError as error:
        sys.exit(f"No se restauró nada: {error}")
