"""account mask and sync job mode

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-20
"""
from alembic import op
import sqlalchemy as sa


revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('plaid_accounts', schema=None) as batch_op:
        batch_op.add_column(sa.Column('mask', sa.String(length=8), nullable=True))
    with op.batch_alter_table('sync_jobs', schema=None) as batch_op:
        batch_op.add_column(sa.Column('mode', sa.String(length=16), nullable=False, server_default='refresh'))


def downgrade():
    with op.batch_alter_table('sync_jobs', schema=None) as batch_op:
        batch_op.drop_column('mode')
    with op.batch_alter_table('plaid_accounts', schema=None) as batch_op:
        batch_op.drop_column('mask')
