"""Counting clothes into a list, sizes of one garment, and what each seller may do

Revision ID: f3a9d2c7b816
Revises: e6c1a8f34d72
Create Date: 2027-01-01
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'f3a9d2c7b816'
down_revision: Union[str, Sequence[str], None] = 'e6c1a8f34d72'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _times() -> list[sa.Column]:
    return [sa.Column(n, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False) for n in ('created_at', 'updated_at')]


def upgrade() -> None:
    op.add_column('users', sa.Column('permissions', sa.JSON(), server_default='[]', nullable=False))
    op.add_column('products', sa.Column('variant_group', sa.Uuid(), nullable=True))
    op.create_table(
        'intake_lists',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('company_id', sa.Uuid(), nullable=False),
        sa.Column('user_id', sa.Uuid(), nullable=False),
        sa.Column('status', sa.String(10), nullable=False),
        sa.Column('supplier_id', sa.Uuid(), nullable=True),
        sa.Column('saved_by', sa.Uuid(), nullable=True),
        sa.Column('saved_at', sa.DateTime(timezone=True), nullable=True),
        *_times(),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['supplier_id'], ['suppliers.id'], ondelete='SET NULL'),
    )
    op.create_index('ix_intake_lists_company_id', 'intake_lists', ['company_id'])
    op.create_table(
        'intake_items',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('list_id', sa.Uuid(), nullable=False),
        sa.Column('company_id', sa.Uuid(), nullable=False),
        sa.Column('position', sa.Integer(), nullable=False),
        sa.Column('product_id', sa.Uuid(), nullable=True),
        sa.Column('barcode', sa.String(64), nullable=True),
        sa.Column('name', sa.String(200), nullable=False),
        sa.Column('quantity', sa.Integer(), nullable=False),
        sa.Column('unit_cost', sa.Numeric(14, 2), nullable=True),
        sa.Column('unit_price', sa.Numeric(14, 2), nullable=True),
        sa.Column('category_id', sa.Uuid(), nullable=True),
        sa.Column('attributes', sa.JSON(), nullable=False),
        sa.Column('group_id', sa.Uuid(), nullable=True),
        sa.Column('last_scan', sa.Uuid(), nullable=True),
        *_times(),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['list_id'], ['intake_lists.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['product_id'], ['products.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['category_id'], ['product_categories.id'], ondelete='SET NULL'),
    )
    op.create_index('ix_intake_items_list_id', 'intake_items', ['list_id'])


def downgrade() -> None:
    op.drop_table('intake_items')
    op.drop_table('intake_lists')
    op.drop_column('products', 'variant_group')
    op.drop_column('users', 'permissions')
