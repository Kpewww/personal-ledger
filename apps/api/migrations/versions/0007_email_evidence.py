"""email evidence parsed from order emails

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-20
"""
from alembic import op
import sqlalchemy as sa


revision = '0007'
down_revision = '0006'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('email_evidence',
    sa.Column('user_id', sa.String(length=64), nullable=False),
    sa.Column('message_id', sa.String(length=128), nullable=False),
    sa.Column('merchant', sa.String(length=120), nullable=True),
    sa.Column('order_id', sa.String(length=80), nullable=True),
    sa.Column('order_date', sa.Date(), nullable=True),
    sa.Column('total_cents', sa.Integer(), nullable=True),
    sa.Column('items', sa.JSON(), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('model', sa.String(length=64), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('user_id', 'message_id')
    )


def downgrade():
    op.drop_table('email_evidence')
