"""The words of each shop: its brands and how she says them

Revision ID: e6c1a8f34d72
Revises: d2f7b9c05e14
Create Date: 2027-01-01
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'e6c1a8f34d72'
down_revision: Union[str, Sequence[str], None] = 'd2f7b9c05e14'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'shop_words',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('company_id', sa.Uuid(), nullable=False),
        sa.Column('heard', sa.String(80), nullable=False),
        sa.Column('meant', sa.String(80), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('company_id', 'heard', name='uq_shop_words_heard'),
    )


def downgrade() -> None:
    op.drop_table('shop_words')
