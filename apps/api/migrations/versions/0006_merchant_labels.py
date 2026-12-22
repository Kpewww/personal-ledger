"""merchant labels from model-assisted classification

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-20
"""
from alembic import op
import sqlalchemy as sa


revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('merchant_labels',
    sa.Column('user_id', sa.String(length=64), nullable=False),
    sa.Column('merchant_key', sa.String(length=120), nullable=False),
    sa.Column('category', sa.String(length=32), nullable=True),
    sa.Column('dining_channel', sa.String(length=16), nullable=True),
    sa.Column('confidence', sa.Float(), nullable=False),
    sa.Column('source', sa.String(length=16), nullable=False),
    sa.Column('model', sa.String(length=64), nullable=True),
    sa.Column('evidence', sa.String(length=200), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('user_id', 'merchant_key')
    )


def downgrade():
    op.drop_table('merchant_labels')
