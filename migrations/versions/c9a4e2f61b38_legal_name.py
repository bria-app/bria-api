"""The name registered in SUNAT, apart from the shop's

Revision ID: c9a4e2f61b38
Revises: b5e1c7d94a20
Create Date: 2026-12-30
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'c9a4e2f61b38'
down_revision: Union[str, Sequence[str], None] = 'b5e1c7d94a20'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('companies', sa.Column('legal_name', sa.String(255), server_default='', nullable=False))
    op.add_column('electronic_documents', sa.Column('issuer_trade_name', sa.String(255), server_default='', nullable=False))


def downgrade() -> None:
    op.drop_column('electronic_documents', 'issuer_trade_name')
    op.drop_column('companies', 'legal_name')
