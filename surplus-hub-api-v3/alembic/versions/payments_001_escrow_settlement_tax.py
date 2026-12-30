"""에스크로 결제·정산·수수료 설정·세금계산서 (SH-24~SH-27)

신규 테이블 4개만 추가한다(기존 테이블 무변경 — downgrade는 역순 테이블 삭제).
부분 유니크 인덱스 3종이 이중 결제·이중 발행을 DB에서 막는다.

Revision ID: payments_001
Revises: wanted_001
Create Date: 2026-12-30
"""
from alembic import op
import sqlalchemy as sa

revision = 'payments_001'
down_revision = 'wanted_001'
branch_labels = None
depends_on = None

# (테이블, 일반 인덱스 컬럼) — 생성 순서. 이름은 모델 index=True의 ix_<table>_<column>과 같다
INDEXES = {
    'settlements': ('seller_id', 'status'),
    'payments': (
        'transaction_id', 'buyer_id', 'seller_id', 'status', 'settlement_id', 'auto_confirm_due_at',
    ),
    'commission_settings': ('effective_from',),
    'tax_invoices': ('settlement_id', 'payment_id', 'recipient_user_id', 'status'),
}
# (이름, 테이블, 컬럼, 조건)
PARTIAL_UNIQUE = (
    ('uq_payments_active_transaction', 'payments', 'transaction_id',
     "status IN ('PENDING', 'ESCROW_HELD', 'DELIVERED', 'CONFIRMED', 'DISPUTED', 'SETTLED')"),
    ('uq_tax_invoices_issued_platform_settlement', 'tax_invoices', 'settlement_id',
     "status = 'ISSUED' AND issuer_type = 'PLATFORM_COMMISSION'"),
    ('uq_tax_invoices_issued_seller_payment', 'tax_invoices', 'payment_id',
     "status = 'ISSUED' AND issuer_type = 'SELLER_DIRECT'"),
)


def _ts(name, nullable=True, **kw):
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable, **kw)


def _fk(name, target, nullable=False):
    return sa.Column(name, sa.Integer(), sa.ForeignKey(target), nullable=nullable)


def upgrade() -> None:
    op.create_table(
        'settlements',
        sa.Column('id', sa.Integer(), primary_key=True),
        _fk('seller_id', 'users.id'),
        sa.Column('period_start', sa.Date(), nullable=False),
        sa.Column('period_end', sa.Date(), nullable=False),
        sa.Column('total_amount', sa.BigInteger(), nullable=False),
        sa.Column('commission_amount', sa.BigInteger(), nullable=False),
        sa.Column('net_amount', sa.BigInteger(), nullable=False),
        sa.Column('payment_count', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(20), nullable=False, server_default='PENDING'),
        sa.Column('bank_name', sa.String(50), nullable=True),
        sa.Column('account_number', sa.String(60), nullable=True),
        _fk('processed_by', 'users.id', nullable=True),
        _ts('processed_at'),
        _ts('created_at', server_default=sa.func.now()),
    )
    op.create_table(
        'payments',
        sa.Column('id', sa.Integer(), primary_key=True),
        _fk('transaction_id', 'transactions.id'),
        _fk('buyer_id', 'users.id'),
        _fk('seller_id', 'users.id'),
        sa.Column('order_id', sa.String(64), nullable=False, unique=True),
        sa.Column('amount', sa.BigInteger(), nullable=False),
        sa.Column('commission_rate', sa.Numeric(5, 2), nullable=False),
        sa.Column('commission_amount', sa.BigInteger(), nullable=False),
        sa.Column('pg_provider', sa.String(30), nullable=False),
        sa.Column('pg_payment_key', sa.String(200), nullable=True),
        sa.Column('status', sa.String(20), nullable=False, server_default='PENDING'),
        sa.Column('delivery_type', sa.String(20), nullable=True),
        sa.Column('dispute_reason', sa.Text(), nullable=True),
        _fk('settlement_id', 'settlements.id', nullable=True),
        _ts('paid_at'),
        _ts('delivered_at'),
        _ts('auto_confirm_due_at'),
        _ts('confirmed_at'),
        _ts('settled_at'),
        _ts('cancelled_at'),
        _ts('created_at', server_default=sa.func.now()),
        _ts('updated_at', server_default=sa.func.now()),
    )
    op.create_table(
        'commission_settings',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('rate', sa.Numeric(5, 2), nullable=False, server_default='3.50'),
        sa.Column('min_amount', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('settlement_cycle', sa.String(30), nullable=False, server_default='WEEKLY_THU'),
        sa.Column('direct_auto_confirm_days', sa.Integer(), nullable=False, server_default='3'),
        sa.Column('delivery_auto_confirm_days', sa.Integer(), nullable=False, server_default='7'),
        sa.Column('tax_invoice_mode', sa.String(30), nullable=False, server_default='PLATFORM_COMMISSION'),
        _ts('effective_from', nullable=False),
        _fk('created_by', 'users.id', nullable=True),
        _ts('created_at', server_default=sa.func.now()),
    )
    op.create_table(
        'tax_invoices',
        sa.Column('id', sa.Integer(), primary_key=True),
        _fk('settlement_id', 'settlements.id', nullable=True),
        _fk('payment_id', 'payments.id', nullable=True),
        sa.Column('issuer_type', sa.String(30), nullable=False),
        _fk('issuer_user_id', 'users.id', nullable=True),
        _fk('recipient_user_id', 'users.id'),
        sa.Column('supply_amount', sa.BigInteger(), nullable=False),
        sa.Column('vat_amount', sa.BigInteger(), nullable=False),
        sa.Column('total_amount', sa.BigInteger(), nullable=False),
        sa.Column('nts_confirm_num', sa.String(32), nullable=False, unique=True),
        sa.Column('provider', sa.String(30), nullable=False, server_default='sandbox'),
        sa.Column('status', sa.String(20), nullable=False, server_default='ISSUED'),
        _ts('issued_at', nullable=False),
        _ts('created_at', server_default=sa.func.now()),
    )
    for table, columns in INDEXES.items():
        for column in columns:
            op.create_index(f'ix_{table}_{column}', table, [column])
    op.create_index('ix_settlements_period', 'settlements', ['period_start', 'period_end'])
    for name, table, column, where in PARTIAL_UNIQUE:
        op.create_index(
            name, table, [column], unique=True,
            postgresql_where=sa.text(where), sqlite_where=sa.text(where),
        )


def downgrade() -> None:
    for name, table, _, _ in reversed(PARTIAL_UNIQUE):
        op.drop_index(name, table_name=table)
    op.drop_index('ix_settlements_period', table_name='settlements')
    for table in ('tax_invoices', 'commission_settings', 'payments', 'settlements'):
        for column in reversed(INDEXES[table]):
            op.drop_index(f'ix_{table}_{column}', table_name=table)
        op.drop_table(table)
