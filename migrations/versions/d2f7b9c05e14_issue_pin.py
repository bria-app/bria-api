"""The key asked for each real comprobante

Revision ID: d2f7b9c05e14
Revises: c9a4e2f61b38
Create Date: 2026-12-30
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'd2f7b9c05e14'
down_revision: Union[str, Sequence[str], None] = 'c9a4e2f61b38'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('companies', sa.Column('issue_pin_hash', sa.String(100), server_default='', nullable=False))


def downgrade() -> None:
    op.drop_column('companies', 'issue_pin_hash')
