"""How each comprobante was paid, and the closing of each day

Revision ID: b5e1c7d94a20
Revises: a8d3f5b27c61
Create Date: 2026-12-30
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'b5e1c7d94a20'
down_revision: Union[str, Sequence[str], None] = 'a8d3f5b27c61'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('electronic_documents', sa.Column('payment_method', sa.String(15), server_default='', nullable=False))
    op.create_table(
        'day_closings',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('company_id', sa.Uuid(), nullable=False),
        sa.Column('day', sa.Date(), nullable=False),
        sa.Column('opening', sa.Numeric(14, 2), nullable=False),
        sa.Column('withdrawn', sa.Numeric(14, 2), nullable=False),
        sa.Column('counted', sa.Numeric(14, 2), nullable=False),
        sa.Column('cash_sales', sa.Numeric(14, 2), nullable=False),
        sa.Column('note', sa.String(250), nullable=False),
        sa.Column('closed_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('company_id', 'day', name='uq_day_closings_day'),
    )


def downgrade() -> None:
    op.drop_table('day_closings')
    op.drop_column('electronic_documents', 'payment_method')
