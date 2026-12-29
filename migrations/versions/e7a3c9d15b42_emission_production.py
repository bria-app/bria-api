"""Real issuing: sealed credentials per company, and credit notes

Revision ID: e7a3c9d15b42
Revises: d4b8a1c6e2f7
Create Date: 2026-12-28
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'e7a3c9d15b42'
down_revision: Union[str, Sequence[str], None] = 'd4b8a1c6e2f7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'emission_credentials',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('company_id', sa.Uuid(), nullable=False),
        sa.Column('sealed', sa.LargeBinary(), nullable=False),
        sa.Column('certificate_name', sa.String(200), nullable=False),
        sa.Column('certificate_expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('sol_user_hint', sa.String(20), nullable=False),
        sa.Column('live', sa.Boolean(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('company_id'),
    )
    op.add_column('electronic_documents', sa.Column('corrects_id', sa.Uuid(), nullable=True))
    op.add_column('electronic_documents', sa.Column('corrects_number', sa.String(15), nullable=True))
    op.add_column('electronic_documents', sa.Column('corrects_reason', sa.String(2), nullable=True))
    op.create_index('ix_electronic_documents_corrects_id', 'electronic_documents', ['corrects_id'])


def downgrade() -> None:
    op.drop_index('ix_electronic_documents_corrects_id', table_name='electronic_documents')
    op.drop_column('electronic_documents', 'corrects_reason')
    op.drop_column('electronic_documents', 'corrects_number')
    op.drop_column('electronic_documents', 'corrects_id')
    op.drop_table('emission_credentials')
