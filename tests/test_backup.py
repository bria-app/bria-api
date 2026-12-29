"""The daily copy: complete, readable, and never put back over existing data."""
from __future__ import annotations

import gzip
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

import app.main  # noqa: F401
from app.config import settings
from app.modules.companies.infrastructure.persistence.models import CompanyModel
from app.modules.emission.infrastructure.persistence.models import EmissionCredentialsModel
from app.modules.products.infrastructure.persistence.models import CategoryModel, ProductModel
from app.modules.sales.infrastructure.persistence.models import SaleModel
from app.shared.infrastructure import backup
from app.shared.infrastructure.database import Base


def _database(revision: str = "v1") -> Engine:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with engine.begin() as c:
        c.execute(text("CREATE TABLE alembic_version (version_num TEXT)"))
        c.execute(text("INSERT INTO alembic_version VALUES (:v)"), {"v": revision})
    return engine


@pytest.fixture()
def full() -> Engine:
    engine = _database()
    with Session(engine) as s:
        company, parent, child, product = uuid4(), uuid4(), uuid4(), uuid4()
        s.add(CompanyModel(id=company, name="Ñandú «Jeans»", tax_id="20123456786", email="a@b.pe"))
        s.add(CategoryModel(id=parent, company_id=company, name="Ropa"))
        s.flush()
        s.add(CategoryModel(id=child, company_id=company, name="Jeans", parent_id=parent))
        s.add(ProductModel(id=product, company_id=company, sku="J", name="Jean", unit_cost=Decimal("40.10"),
                           unit_price=Decimal("90"), custom_attributes={"talla": ["30", 32]}))
        s.add(SaleModel(company_id=company, product_id=product, sale_date=date(2026, 12, 29), quantity=1,
                        unit_price=Decimal("90"), total_amount=Decimal("90")))
        s.add(EmissionCredentialsModel(company_id=company, sealed=b"\x00\xff", certificate_name="x", sol_user_hint="x",
                                       certificate_expires_at=datetime(2027, 1, 1, tzinfo=timezone.utc), live=True))
        s.commit()
    return engine


def test_a_copy_brings_everything_back_with_real_issuing_off(full: Engine, tmp_path: Path) -> None:
    path = tmp_path / "copia.jsonl.gz"
    rows = backup.dump(full, path)
    empty = _database()
    assert backup.restore(empty, path) == rows == 6
    for table in Base.metadata.sorted_tables:
        with full.connect() as a, empty.connect() as b:
            before, after = [sorted(map(repr, c.execute(select(table)).mappings())) for c in (a, b)]
        if table.name != "emission_credentials":
            assert before == after, table.name
    with Session(empty) as s:
        saved = s.execute(select(EmissionCredentialsModel)).scalar_one()
        assert (saved.sealed, saved.live) == (b"\x00\xff", False)


def test_it_refuses_what_is_not_safe(full: Engine, tmp_path: Path) -> None:
    path = tmp_path / "copia.jsonl.gz"
    backup.dump(full, path)
    with pytest.raises(ValueError, match="not empty"):
        backup.restore(full, path)
    with pytest.raises(ValueError, match="version"):
        backup.restore(_database("v2"), path)
    lines = gzip.decompress(path.read_bytes()).splitlines(keepends=True)
    path.write_bytes(gzip.compress(b"".join(lines[:-2])))
    empty = _database()
    with pytest.raises(ValueError, match="incomplete"):
        backup.restore(empty, path)
    with empty.connect() as c:
        assert c.execute(select(func.count()).select_from(CompanyModel)).scalar_one() == 0


def test_one_a_day_and_only_the_latest_are_kept(full: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert backup.back_up_today(full) is False and backup.last_copy() is None  # not configured
    monkeypatch.setattr(settings, "backup_dir", str(tmp_path / "copias"))
    (tmp_path / "copias").mkdir()
    for day in range(1, 32):
        (tmp_path / "copias" / f"bria-2020-01-{day:02d}.jsonl.gz").write_bytes(b"")
    assert backup.back_up_today(full) is True and backup.back_up_today(full) is False
    assert len(backup.copies()) == backup.KEEP and backup.copies()[-1].stat().st_size > 0
    assert backup.last_copy() is not None
