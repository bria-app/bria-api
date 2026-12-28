"""Electronic comprobantes sent to SUNAT (module «Emitir»)

Revision ID: c1e7f4a90d35
Revises: a7c2e5f9b014
Create Date: 2026-12-28

A table of its own: these comprobantes have free-text lines and never touch the till's
invoices, the sales or the inventory.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'c1e7f4a90d35'
down_revision: Union[str, Sequence[str], None] = 'a7c2e5f9b014'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'electronic_documents',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('company_id', sa.Uuid(), nullable=False),
        sa.Column('request_id', sa.Uuid(), nullable=False),
        sa.Column('environment', sa.String(10), nullable=False),
        sa.Column('document_type', sa.String(10), nullable=False),
        sa.Column('series', sa.String(4), nullable=False),
        sa.Column('correlativo', sa.Integer(), nullable=False),
        sa.Column('issuer_ruc', sa.String(11), nullable=False),
        sa.Column('issuer_name', sa.String(255), nullable=False),
        sa.Column('issuer_address', sa.String(255), nullable=False),
        sa.Column('client_doc_type', sa.String(10), nullable=False),
        sa.Column('client_doc_number', sa.String(11), nullable=False),
        sa.Column('client_name', sa.String(255), nullable=False),
        sa.Column('client_address', sa.String(255), nullable=False),
        sa.Column('lines', sa.JSON(), nullable=False),
        sa.Column('subtotal', sa.Numeric(14, 2), nullable=False),
        sa.Column('igv', sa.Numeric(14, 2), nullable=False),
        sa.Column('total', sa.Numeric(14, 2), nullable=False),
        sa.Column('issued_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('status', sa.String(10), nullable=False),
        sa.Column('sunat_code', sa.String(10), nullable=False),
        sa.Column('sunat_message', sa.String(1000), nullable=False),
        sa.Column('xml', sa.LargeBinary(), nullable=False),
        sa.Column('xml_hash', sa.String(100), nullable=False),
        sa.Column('cdr', sa.LargeBinary(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('company_id', 'request_id', name='uq_electronic_documents_request'),
        sa.UniqueConstraint(
            'company_id', 'environment', 'series', 'correlativo', name='uq_electronic_documents_number'
        ),
    )
    op.create_index('ix_electronic_documents_company_id', 'electronic_documents', ['company_id'])


def downgrade() -> None:
    op.drop_index('ix_electronic_documents_company_id', table_name='electronic_documents')
    op.drop_table('electronic_documents')
