"""구매자 결제 화면·가상계좌·정산 계좌·지급 상태

- seller_payout_accounts 신규, users.business_number 추가
- payments: 결제수단, 가상계좌, 환불 계좌 컬럼과 WAITING_DEPOSIT 상태(부분 유니크 인덱스 재생성)
- settlements: 지급 요청 참조·실패 사유

Revision ID: payments_002
Revises: payments_001
Create Date: 2026-12-31
"""
from alembic import op
import sqlalchemy as sa

revision = 'payments_002'
down_revision = 'payments_001'
branch_labels = None
depends_on = None

ACTIVE_INDEX = 'uq_payments_active_transaction'
BEFORE = "status IN ('PENDING', 'ESCROW_HELD', 'DELIVERED', 'CONFIRMED', 'DISPUTED', 'SETTLED')"
AFTER = (
    "status IN ('PENDING', 'WAITING_DEPOSIT', 'ESCROW_HELD', 'DELIVERED', 'CONFIRMED', 'DISPUTED', 'SETTLED')"
)


def _ts(name, **kw):
    return sa.Column(name, sa.DateTime(timezone=True), nullable=True, **kw)


def _payment_columns():
    return (
        sa.Column('method', sa.String(20), nullable=True),
        sa.Column('virtual_bank_code', sa.String(3), nullable=True),
        sa.Column('virtual_account_number', sa.String(20), nullable=True),
        _ts('deposit_due_at'),
        sa.Column('refund_bank_code', sa.String(3), nullable=True),
        sa.Column('refund_account_enc', sa.Text(), nullable=True),
        sa.Column('refund_holder_name', sa.String(50), nullable=True),
    )


def _settlement_columns():
    return (
        sa.Column('payout_ref', sa.String(50), nullable=True),
        _ts('payout_requested_at'),
        sa.Column('payout_failure_reason', sa.String(300), nullable=True),
    )


def _recreate_active_index(where: str) -> None:
    op.drop_index(ACTIVE_INDEX, table_name='payments')
    op.create_index(
        ACTIVE_INDEX, 'payments', ['transaction_id'], unique=True,
        postgresql_where=sa.text(where), sqlite_where=sa.text(where),
    )


def upgrade() -> None:
    op.add_column('users', sa.Column('business_number', sa.String(10), nullable=True))
    op.create_table(
        'seller_payout_accounts',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=False, unique=True),
        sa.Column('business_type', sa.String(30), nullable=False),
        sa.Column('company_name', sa.String(100), nullable=True),
        sa.Column('representative_name', sa.String(100), nullable=True),
        sa.Column('business_address', sa.String(200), nullable=True),
        sa.Column('phone', sa.String(20), nullable=False),
        sa.Column('bank_code', sa.String(3), nullable=False),
        sa.Column('account_number_enc', sa.Text(), nullable=False),
        sa.Column('account_last4', sa.String(4), nullable=False),
        sa.Column('holder_name', sa.String(50), nullable=False),
        _ts('created_at', server_default=sa.func.now()),
        _ts('updated_at', server_default=sa.func.now()),
    )
    for column in _payment_columns():
        op.add_column('payments', column)
    _recreate_active_index(AFTER)
    for column in _settlement_columns():
        op.add_column('settlements', column)
    op.create_index('uq_settlements_payout_ref', 'settlements', ['payout_ref'], unique=True)


def downgrade() -> None:
    # 지급 중인 정산을 PENDING으로 되돌리면 같은 돈을 두 번 보낼 수 있다
    paying = op.get_bind().execute(sa.text("SELECT COUNT(*) FROM settlements WHERE status = 'PAYING'")).scalar()
    if paying:
        raise RuntimeError(f"지급 중(PAYING)인 정산 {paying}건의 결과를 먼저 확정하세요")
    # 입금 대기 결제는 이전 스키마에 없는 상태다. 돈이 들어오기 전이므로 취소로 닫는다
    op.execute("UPDATE payments SET status = 'CANCELLED' WHERE status = 'WAITING_DEPOSIT'")
    op.execute("UPDATE settlements SET status = 'PENDING' WHERE status = 'FAILED'")
    op.drop_index('uq_settlements_payout_ref', table_name='settlements')
    for column in reversed(_settlement_columns()):
        op.drop_column('settlements', column.name)
    _recreate_active_index(BEFORE)
    for column in reversed(_payment_columns()):
        op.drop_column('payments', column.name)
    op.drop_table('seller_payout_accounts')
    op.drop_column('users', 'business_number')
