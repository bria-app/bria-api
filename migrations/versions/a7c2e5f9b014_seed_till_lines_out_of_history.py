"""Seeded till sales leave the demo's import batch

Revision ID: a7c2e5f9b014
Revises: f3a9c1d7e5b2
Create Date: 2026-11-20

The demo seeds used to leave their till sales inside their sales batch: ``seed_demo_history``
(PetHouse Lima) for its last 60 days, and bria-local's ``seed_pethouse_miraflores`` («seed_mype30»)
for every sale, since all of its sales are till tickets. Ventas › «Historial importado»
lists the lines that have a batch, so those till sales showed up there, mixed with the
imported history (HU0018, CP040). The seeds no longer do that; this moves the lines they
already wrote out of their batch and fixes each batch's count and period.

Only lines of the seed's own batch that belong to a ticket are touched: a real import keeps
its batch even when its rows became tickets. Running it again changes nothing.
"""
from typing import Sequence, Union

from alembic import op

revision: str = 'a7c2e5f9b014'
down_revision: Union[str, Sequence[str], None] = 'f3a9c1d7e5b2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# The batches of the two demo seeds: PetHouse Lima (bria-api) and PetHouse Miraflores (bria-local).
SEED_BATCHES = "SELECT id FROM sales_batches WHERE source_file IN ('seed_demo_history', 'seed_mype30')"


def upgrade() -> None:
    op.execute(
        f"UPDATE sales SET batch_id = NULL WHERE order_id IS NOT NULL AND batch_id IN ({SEED_BATCHES})"
    )
    op.execute(
        f"""
        UPDATE sales_batches SET
            row_count = (SELECT COUNT(*) FROM sales s WHERE s.batch_id = sales_batches.id),
            period_start = (SELECT MIN(s.sale_date) FROM sales s WHERE s.batch_id = sales_batches.id),
            period_end = (SELECT MAX(s.sale_date) FROM sales s WHERE s.batch_id = sales_batches.id)
        WHERE id IN ({SEED_BATCHES})
        """
    )


def downgrade() -> None:
    # Which till lines used to sit in the batch is not recorded; leaving them out is harmless.
    pass
