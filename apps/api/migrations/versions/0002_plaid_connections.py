"""plaid connections

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-18
"""
from alembic import op
import sqlalchemy as sa


revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('plaid_accounts',
    sa.Column('connection_id', sa.String(length=64), nullable=False),
    sa.Column('account_id', sa.String(length=128), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('type', sa.String(length=32), nullable=False),
    sa.Column('subtype', sa.String(length=64), nullable=True),
    sa.Column('current_cents', sa.Integer(), nullable=True),
    sa.Column('available_cents', sa.Integer(), nullable=True),
    sa.Column('limit_cents', sa.Integer(), nullable=True),
    sa.Column('iso_currency_code', sa.String(length=8), nullable=True),
    sa.Column('last_updated_datetime', sa.String(length=40), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('connection_id', 'account_id')
    )
    with op.batch_alter_table('connections', schema=None) as batch_op:
        batch_op.add_column(sa.Column('plaid_env', sa.String(length=16), nullable=True))
        batch_op.add_column(sa.Column('item_id', sa.String(length=128), nullable=True))
        batch_op.add_column(sa.Column('institution_id', sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column('access_token_enc', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('status', sa.String(length=32), nullable=False, server_default='ready'))
        batch_op.add_column(sa.Column('last_error_code', sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column('linked_on', sa.Date(), nullable=True))
        batch_op.add_column(sa.Column('days_requested', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('transactions_update_status', sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column('transactions_last_successful_update', sa.String(length=40), nullable=True))
        batch_op.add_column(sa.Column('transactions_last_failed_update', sa.String(length=40), nullable=True))
        batch_op.add_column(sa.Column('app_last_successful_read_at', sa.DateTime(timezone=True), nullable=True))
        batch_op.create_unique_constraint('uq_connections_item_id', ['item_id'])
        batch_op.drop_column('access_token_ref')


def downgrade():
    with op.batch_alter_table('connections', schema=None) as batch_op:
        batch_op.add_column(sa.Column('access_token_ref', sa.VARCHAR(length=200), nullable=True))
        batch_op.drop_constraint('uq_connections_item_id', type_='unique')
        batch_op.drop_column('app_last_successful_read_at')
        batch_op.drop_column('transactions_last_failed_update')
        batch_op.drop_column('transactions_last_successful_update')
        batch_op.drop_column('transactions_update_status')
        batch_op.drop_column('days_requested')
        batch_op.drop_column('linked_on')
        batch_op.drop_column('last_error_code')
        batch_op.drop_column('status')
        batch_op.drop_column('access_token_enc')
        batch_op.drop_column('institution_id')
        batch_op.drop_column('item_id')
        batch_op.drop_column('plaid_env')

    op.drop_table('plaid_accounts')
