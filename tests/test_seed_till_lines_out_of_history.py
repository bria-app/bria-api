"""CP040 / HU0018: «Historial importado» never lists what was sold at the till.

The demo seed used to leave its till lines (the last 60 days, grouped into tickets) inside its
import batch. Migration a7c2e5f9b014 moves them out; a real import keeps its batch.
"""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import sqlalchemy as sa

MIGRATION = Path(__file__).resolve().parents[1] / "migrations" / "versions" / "a7c2e5f9b014_seed_till_lines_out_of_history.py"


def _load_migration(conn):
    spec = importlib.util.spec_from_file_location("seed_till_lines_migration", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.op = SimpleNamespace(execute=lambda sql: conn.execute(sa.text(sql)))
    return module


def _db():
    engine = sa.create_engine("sqlite://")
    conn = engine.connect()
    conn.execute(sa.text(
        "CREATE TABLE sales_batches (id TEXT PRIMARY KEY, source_file TEXT, row_count INT, period_start DATE, period_end DATE)"
    ))
    conn.execute(sa.text("CREATE TABLE sales (id TEXT PRIMARY KEY, batch_id TEXT, order_id TEXT, sale_date DATE)"))
    conn.execute(sa.text(
        "INSERT INTO sales_batches VALUES ('seed', 'seed_demo_history', 4, '2025-01-01', '2026-11-15'),"
        " ('csv', 'ventas_2025.xlsx', 2, '2025-03-01', '2025-03-02'),"
        " ('m30', 'seed_mype30', 2, '2024-05-01', '2026-11-15')"
    ))
    conn.execute(sa.text(
        "INSERT INTO sales VALUES"
        " ('h1', 'seed', NULL, '2025-01-01'),"      # seeded history: stays imported
        " ('h2', 'seed', NULL, '2026-09-16'),"
        " ('t1', 'seed', 'o1', '2026-09-17'),"      # seeded till sale: must leave the batch
        " ('t2', 'seed', 'o2', '2026-11-15'),"
        " ('i1', 'csv', 'o3', '2025-03-01'),"       # real import turned into a ticket: stays imported
        " ('i2', 'csv', NULL, '2025-03-02'),"
        " ('p1', NULL, 'o4', '2026-11-19'),"        # sold at the till in the app
        " ('m1', 'm30', 'o5', '2024-05-01'),"       # PetHouse Miraflores (bria-local): every sale is a till ticket
        " ('m2', 'm30', 'o6', '2026-11-15')"
    ))
    return conn


def _imported(conn):
    return {r[0] for r in conn.execute(sa.text("SELECT id FROM sales WHERE batch_id IS NOT NULL"))}


def test_seeded_till_sales_leave_the_imported_history():
    conn = _db()
    migration = _load_migration(conn)

    migration.upgrade()

    assert _imported(conn) == {"h1", "h2", "i1", "i2"}
    seed = conn.execute(sa.text("SELECT row_count, period_start, period_end FROM sales_batches WHERE id = 'seed'")).one()
    assert tuple(seed) == (2, "2025-01-01", "2026-09-16")
    csv = conn.execute(sa.text("SELECT row_count FROM sales_batches WHERE id = 'csv'")).scalar_one()
    assert csv == 2
    m30 = conn.execute(sa.text("SELECT row_count, period_start FROM sales_batches WHERE id = 'm30'")).one()
    assert tuple(m30) == (0, None)


def test_running_it_again_changes_nothing():
    conn = _db()
    migration = _load_migration(conn)
    migration.upgrade()
    before = conn.execute(sa.text("SELECT id, batch_id, order_id FROM sales ORDER BY id")).all()

    migration.upgrade()

    assert conn.execute(sa.text("SELECT id, batch_id, order_id FROM sales ORDER BY id")).all() == before
    assert _imported(conn) == {"h1", "h2", "i1", "i2"}
