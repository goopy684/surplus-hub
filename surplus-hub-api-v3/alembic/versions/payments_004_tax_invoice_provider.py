"""세금계산서 발행 요청 상태: 승인번호를 나중에 받는 발행 서비스 지원

Revision ID: payments_004
Revises: payments_003
Create Date: 2026-12-31
"""
from alembic import op
import sqlalchemy as sa

revision = 'payments_004'
down_revision = 'payments_003'
branch_labels = None
depends_on = None

# (인덱스 이름, 컬럼, 발행 주체)
INDEXES = (
    ('uq_tax_invoices_issued_platform_settlement', 'settlement_id', 'PLATFORM_COMMISSION'),
    ('uq_tax_invoices_issued_seller_payment', 'payment_id', 'SELLER_DIRECT'),
)
REF_UNIQUE = 'tax_invoices_provider_ref_key'


def _recreate_indexes(status: str) -> None:
    for name, column, issuer in INDEXES:
        op.drop_index(name, table_name='tax_invoices')
        op.create_index(name, 'tax_invoices', [column], unique=True,
                        postgresql_where=sa.text(f"{status} AND issuer_type = '{issuer}'"))


def upgrade() -> None:
    op.add_column('tax_invoices', sa.Column('supply_date', sa.Date(), nullable=True))
    op.add_column('tax_invoices', sa.Column('provider_ref', sa.String(64), nullable=True))
    op.add_column('tax_invoices', sa.Column('provider_key', sa.String(200), nullable=True))
    op.add_column('tax_invoices', sa.Column('provider_message', sa.String(300), nullable=True))
    op.create_unique_constraint(REF_UNIQUE, 'tax_invoices', ['provider_ref'])
    op.create_index('ix_tax_invoices_provider_key', 'tax_invoices', ['provider_key'])
    op.alter_column('tax_invoices', 'nts_confirm_num', existing_type=sa.String(32), nullable=True)
    _recreate_indexes("status IN ('ISSUING', 'ISSUED')")


def downgrade() -> None:
    # 승인번호가 없는 요청 기록은 예전 스키마에 담을 수 없다
    op.execute("DELETE FROM tax_invoices WHERE status <> 'ISSUED'")
    _recreate_indexes("status = 'ISSUED'")
    op.alter_column('tax_invoices', 'nts_confirm_num', existing_type=sa.String(32), nullable=False)
    op.drop_index('ix_tax_invoices_provider_key', table_name='tax_invoices')
    op.drop_constraint(REF_UNIQUE, 'tax_invoices', type_='unique')
    for name in ('provider_message', 'provider_key', 'provider_ref', 'supply_date'):
        op.drop_column('tax_invoices', name)
