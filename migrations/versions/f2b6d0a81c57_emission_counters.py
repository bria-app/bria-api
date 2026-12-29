"""Highest number reached by each series, so numbering never goes back

Revision ID: f2b6d0a81c57
Revises: e7a3c9d15b42
Create Date: 2026-12-29
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'f2b6d0a81c57'
down_revision: Union[str, Sequence[str], None] = 'e7a3c9d15b42'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'emission_counters',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('company_id', sa.Uuid(), nullable=False),
        sa.Column('environment', sa.String(10), nullable=False),
        sa.Column('series', sa.String(4), nullable=False),
        sa.Column('last', sa.Integer(), nullable=False),
        sa.Column('confirmed', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('company_id', 'environment', 'series', name='uq_emission_counters_series'),
    )


def downgrade() -> None:
    op.drop_table('emission_counters')
