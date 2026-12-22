"""defer ledger republish after order emails: per-user pending flag

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-19
"""
from alembic import op
import sqlalchemy as sa


revision = '0014'
down_revision = '0013'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('user_settings', sa.Column('evidence_pending', sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    op.drop_column('user_settings', 'evidence_pending')
