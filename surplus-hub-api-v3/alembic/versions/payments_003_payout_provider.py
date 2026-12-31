"""지급대행 판매자 등록 상태와 지급 요청 id

Revision ID: payments_003
Revises: payments_002
Create Date: 2026-12-31
"""
from alembic import op
import sqlalchemy as sa

revision = 'payments_003'
down_revision = 'payments_002'
branch_labels = None
depends_on = None

UNIQUE = 'seller_payout_accounts_provider_seller_id_key'


def upgrade() -> None:
    op.add_column('seller_payout_accounts', sa.Column('provider_env', sa.String(30), nullable=True))
    op.add_column('seller_payout_accounts', sa.Column('provider_seller_id', sa.String(64), nullable=True))
    op.add_column('seller_payout_accounts', sa.Column('provider_status', sa.String(30), nullable=True))
    op.add_column('seller_payout_accounts', sa.Column('provider_error', sa.String(300), nullable=True))
    op.create_unique_constraint(UNIQUE, 'seller_payout_accounts', ['provider_seller_id'])
    op.add_column('settlements', sa.Column('payout_id', sa.String(64), nullable=True))


def downgrade() -> None:
    op.drop_column('settlements', 'payout_id')
    op.drop_constraint(UNIQUE, 'seller_payout_accounts', type_='unique')
    for name in ('provider_error', 'provider_status', 'provider_seller_id', 'provider_env'):
        op.drop_column('seller_payout_accounts', name)
