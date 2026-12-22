"""manual subscription marks (stopped / active / not a subscription)

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-20
"""
from alembic import op
import sqlalchemy as sa


revision = '0009'
down_revision = '0008'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('subscription_marks',
    sa.Column('user_id', sa.String(length=64), nullable=False),
    sa.Column('merchant_key', sa.String(length=120), nullable=False),
    sa.Column('action', sa.String(length=16), nullable=False),
    sa.Column('name', sa.String(length=80), nullable=True),
    sa.Column('cadence', sa.String(length=16), nullable=True),
    sa.Column('amount_cents', sa.Integer(), nullable=True),
    sa.Column('marked_on', sa.Date(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('user_id', 'merchant_key')
    )


def downgrade():
    op.drop_table('subscription_marks')
