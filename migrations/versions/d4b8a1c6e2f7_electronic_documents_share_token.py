"""Secret link to the PDF of each electronic comprobante

Revision ID: d4b8a1c6e2f7
Revises: c1e7f4a90d35
Create Date: 2026-12-28
"""
import secrets
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'd4b8a1c6e2f7'
down_revision: Union[str, Sequence[str], None] = 'c1e7f4a90d35'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('electronic_documents', sa.Column('share_token', sa.String(64), nullable=True))
    table = sa.table('electronic_documents', sa.column('id', sa.Uuid()), sa.column('share_token', sa.String()))
    connection = op.get_bind()
    for (document_id,) in connection.execute(sa.select(table.c.id)).all():
        connection.execute(
            table.update().where(table.c.id == document_id).values(share_token=secrets.token_urlsafe(24))
        )
    op.alter_column('electronic_documents', 'share_token', nullable=False)
    op.create_index('ix_electronic_documents_share_token', 'electronic_documents', ['share_token'], unique=True)


def downgrade() -> None:
    op.drop_index('ix_electronic_documents_share_token', table_name='electronic_documents')
    op.drop_column('electronic_documents', 'share_token')
