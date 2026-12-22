"""self-service tokens for the receipt push script

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-20
"""
from alembic import op
import sqlalchemy as sa


revision = '0008'
down_revision = '0007'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('evidence_tokens',
    sa.Column('user_id', sa.String(length=64), nullable=False),
    sa.Column('token_hash', sa.String(length=64), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('last_used_at', sa.DateTime(timezone=True), nullable=True),
    sa.PrimaryKeyConstraint('user_id')
    )
    op.create_index('ix_evidence_tokens_token_hash', 'evidence_tokens', ['token_hash'], unique=True)


def downgrade():
    op.drop_index('ix_evidence_tokens_token_hash', table_name='evidence_tokens')
    op.drop_table('evidence_tokens')
