"""One step to sell, charge and issue: the sale keeps its comprobante, its payments and who asked for it

Revision ID: a7c4e1b90d53
Revises: f3a9d2c7b816
Create Date: 2027-01-01
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'a7c4e1b90d53'
down_revision: Union[str, Sequence[str], None] = 'f3a9d2c7b816'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('sales_orders', sa.Column('request_id', sa.Uuid(), nullable=True))
    op.add_column('sales_orders', sa.Column('payments', sa.JSON(), server_default='[]', nullable=False))
    op.add_column('sales_orders', sa.Column('comprobante_id', sa.Uuid(), nullable=True))
    op.create_index('ix_sales_orders_comprobante_id', 'sales_orders', ['comprobante_id'])
    op.create_unique_constraint('uq_sales_orders_request', 'sales_orders', ['company_id', 'request_id'])
    op.add_column('electronic_documents', sa.Column('sale', sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column('electronic_documents', 'sale')
    op.drop_constraint('uq_sales_orders_request', 'sales_orders', type_='unique')
    op.drop_index('ix_sales_orders_comprobante_id', 'sales_orders')
    for name in ('comprobante_id', 'payments', 'request_id'):
        op.drop_column('sales_orders', name)
