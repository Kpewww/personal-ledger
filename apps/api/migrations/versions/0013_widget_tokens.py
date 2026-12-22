"""read-only widget tokens for the phone home-screen widget

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-15
"""
from alembic import op
import sqlalchemy as sa


revision = '0013'
down_revision = '0012'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('widget_tokens',
    sa.Column('user_id', sa.String(length=64), nullable=False),
    sa.Column('token_hash', sa.String(length=64), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('last_used_at', sa.DateTime(timezone=True), nullable=True),
    sa.PrimaryKeyConstraint('user_id')
    )
    op.create_index('ix_widget_tokens_token_hash', 'widget_tokens', ['token_hash'], unique=True)


def downgrade():
    op.drop_index('ix_widget_tokens_token_hash', table_name='widget_tokens')
    op.drop_table('widget_tokens')
