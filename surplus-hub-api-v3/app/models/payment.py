from decimal import Decimal

from sqlalchemy import BigInteger, Column, Date, DateTime, ForeignKey, Index, Integer, Numeric, String, Text, text
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.db.base import Base

# 결제(에스크로) 상태
PENDING = "PENDING"
WAITING_DEPOSIT = "WAITING_DEPOSIT"  # 가상계좌 발급, 입금 전
ESCROW_HELD = "ESCROW_HELD"
DELIVERED = "DELIVERED"
CONFIRMED = "CONFIRMED"
SETTLED = "SETTLED"
DISPUTED = "DISPUTED"
CANCELLED = "CANCELLED"  # 승인 전 취소
REFUNDED = "REFUNDED"  # 승인 후 환불
# 같은 거래의 재결제를 막는 상태. uq_payments_active_transaction 조건과 같아야 한다
ACTIVE_STATUSES = (PENDING, WAITING_DEPOSIT, ESCROW_HELD, DELIVERED, CONFIRMED, DISPUTED, SETTLED)
# 구매자의 돈이 걸려 있어 거래를 결제 밖에서 완료·취소하면 안 되는 상태
IN_PROGRESS_STATUSES = (WAITING_DEPOSIT, ESCROW_HELD, DELIVERED, DISPUTED)

# 결제수단
TRANSFER = "TRANSFER"
VIRTUAL_ACCOUNT = "VIRTUAL_ACCOUNT"
CARD = "CARD"
OTHER = "OTHER"

# 정산 상태 (PENDING은 결제와 공용). PENDING → PAYING → COMPLETED | FAILED, FAILED는 다시 지급할 수 있다
PAYING = "PAYING"
COMPLETED = "COMPLETED"
FAILED = "FAILED"

# 판매자 유형 (토스 지급대행 businessType과 같은 값)
INDIVIDUAL = "INDIVIDUAL"
INDIVIDUAL_BUSINESS = "INDIVIDUAL_BUSINESS"
CORPORATE = "CORPORATE"

# 지급대행 판매자 심사 상태 (토스 Seller.status와 같은 값)
SELLER_APPROVAL_REQUIRED = "APPROVAL_REQUIRED"  # 본인인증 전
SELLER_PARTIALLY_APPROVED = "PARTIALLY_APPROVED"  # 1주일 1천만 원 미만까지 지급 가능
SELLER_KYC_REQUIRED = "KYC_REQUIRED"  # 고객확인 전에는 지급 불가
SELLER_APPROVED = "APPROVED"
SELLER_STATUSES = (
    SELLER_APPROVAL_REQUIRED, SELLER_PARTIALLY_APPROVED, SELLER_KYC_REQUIRED, SELLER_APPROVED,
)
SELLER_PAYABLE = (SELLER_PARTIALLY_APPROVED, SELLER_APPROVED)

# 세금계산서. ISSUING → ISSUED | FAILED, FAILED는 새 행으로 다시 발행한다
ISSUING = "ISSUING"  # 발행을 요청했고 국세청 승인번호를 기다린다
ISSUED = "ISSUED"
INVOICE_ACTIVE = (ISSUING, ISSUED)  # uq_tax_invoices_issued_* 조건과 같아야 한다
PLATFORM_COMMISSION = "PLATFORM_COMMISSION"  # 플랫폼→판매자, 정산 단위 수수료
SELLER_DIRECT = "SELLER_DIRECT"  # 판매자→구매자, 결제 단위 거래대금

_ACTIVE_PAYMENT = text(
    "status IN ('PENDING', 'WAITING_DEPOSIT', 'ESCROW_HELD', 'DELIVERED', 'CONFIRMED', 'DISPUTED', 'SETTLED')"
)
_ISSUED_PLATFORM = text("status IN ('ISSUING', 'ISSUED') AND issuer_type = 'PLATFORM_COMMISSION'")
_ISSUED_SELLER = text("status IN ('ISSUING', 'ISSUED') AND issuer_type = 'SELLER_DIRECT'")


class SellerPayoutAccount(Base):
    """판매자가 정산금을 받을 계좌. 계좌번호는 암호문만 저장하고 화면에는 끝 4자리만 쓴다.

    사업자등록번호는 users.business_number가 정본이다.
    """

    __tablename__ = "seller_payout_accounts"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, unique=True)
    business_type = Column(String(30), nullable=False)
    company_name = Column(String(100), nullable=True)
    representative_name = Column(String(100), nullable=True)
    business_address = Column(String(200), nullable=True)  # 전자상거래법 제20조: 결제 전에 구매자에게 보여준다
    phone = Column(String(20), nullable=False)  # 지급대행 셀러 등록·본인인증에 필요
    bank_code = Column(String(3), nullable=False)
    account_number_enc = Column(Text, nullable=False)
    account_last4 = Column(String(4), nullable=False)
    holder_name = Column(String(50), nullable=False)
    # 지급대행에 등록한 판매자. provider_status가 비어 있으면 위 계좌를 아직 보내지 못한 것이라 지급하지 않는다
    provider_env = Column(String(30), nullable=True)  # 등록한 환경(payments.pg_provider와 같은 값). 다르면 다시 등록한다
    provider_seller_id = Column(String(64), nullable=True, unique=True)
    provider_status = Column(String(30), nullable=True)
    provider_error = Column(String(300), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class Settlement(Base):
    """판매자별 정산 묶음. 집계 시 PENDING, 지급 요청 시 PAYING, 지급 결과에 따라 COMPLETED/FAILED."""

    __tablename__ = "settlements"
    __table_args__ = (
        Index("ix_settlements_period", "period_start", "period_end"),
        Index("uq_settlements_payout_ref", "payout_ref", unique=True),
    )

    id = Column(Integer, primary_key=True)
    seller_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    period_start = Column(Date, nullable=False)
    period_end = Column(Date, nullable=False)
    total_amount = Column(BigInteger, nullable=False)
    commission_amount = Column(BigInteger, nullable=False)
    net_amount = Column(BigInteger, nullable=False)
    payment_count = Column(Integer, nullable=False)
    status = Column(String(20), nullable=False, default=PENDING, index=True)
    # 지급을 요청한 시점의 계좌 스냅샷. account_number는 끝 4자리만 남긴 표시용 값이다
    bank_name = Column(String(50), nullable=True)
    account_number = Column(String(60), nullable=True)
    payout_ref = Column(String(50), nullable=True)  # 지급대행 refPayoutId. 시도마다 새로 만든다
    payout_id = Column(String(64), nullable=True)  # 지급대행이 발급한 id. 요청 응답을 받지 못하면 비어 있다
    payout_requested_at = Column(DateTime(timezone=True), nullable=True)
    payout_failure_reason = Column(String(300), nullable=True)
    processed_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    processed_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    seller = relationship("User", foreign_keys=[seller_id])


class Payment(Base):
    """거래 1건의 에스크로 결제. 수수료율·수수료는 생성 시점 스냅샷이다."""

    __tablename__ = "payments"
    __table_args__ = (
        Index(
            "uq_payments_active_transaction", "transaction_id",
            unique=True, postgresql_where=_ACTIVE_PAYMENT, sqlite_where=_ACTIVE_PAYMENT,
        ),
    )

    id = Column(Integer, primary_key=True)
    transaction_id = Column(Integer, ForeignKey("transactions.id"), nullable=False, index=True)
    buyer_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    seller_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    order_id = Column(String(64), nullable=False, unique=True)
    amount = Column(BigInteger, nullable=False)
    commission_rate = Column(Numeric(5, 2), nullable=False)
    commission_amount = Column(BigInteger, nullable=False)
    pg_provider = Column(String(30), nullable=False)
    pg_payment_key = Column(String(200), nullable=True)
    method = Column(String(20), nullable=True)  # 승인 뒤에 알 수 있다
    virtual_bank_code = Column(String(3), nullable=True)
    virtual_account_number = Column(String(20), nullable=True)
    deposit_due_at = Column(DateTime(timezone=True), nullable=True)
    # 가상계좌 결제를 환불받을 구매자 계좌. 번호는 암호문만 저장한다
    refund_bank_code = Column(String(3), nullable=True)
    refund_account_enc = Column(Text, nullable=True)
    refund_holder_name = Column(String(50), nullable=True)
    status = Column(String(20), nullable=False, default=PENDING, index=True)
    delivery_type = Column(String(20), nullable=True)  # DIRECT / DELIVERY
    dispute_reason = Column(Text, nullable=True)
    settlement_id = Column(Integer, ForeignKey("settlements.id"), nullable=True, index=True)

    paid_at = Column(DateTime(timezone=True), nullable=True)
    delivered_at = Column(DateTime(timezone=True), nullable=True)
    auto_confirm_due_at = Column(DateTime(timezone=True), nullable=True, index=True)
    confirmed_at = Column(DateTime(timezone=True), nullable=True)
    settled_at = Column(DateTime(timezone=True), nullable=True)
    cancelled_at = Column(DateTime(timezone=True), nullable=True)  # 취소·환불 공용
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    transaction = relationship("Transaction")


class CommissionSetting(Base):
    """수수료·정산 정책. 변경할 때마다 새 행을 쌓고 최신 행을 쓴다(이력 보존)."""

    __tablename__ = "commission_settings"

    id = Column(Integer, primary_key=True)
    rate = Column(Numeric(5, 2), nullable=False, default=Decimal("3.50"))
    min_amount = Column(BigInteger, nullable=False, default=0)  # 최소 수수료(원)
    settlement_cycle = Column(String(30), nullable=False, default="WEEKLY_THU")
    direct_auto_confirm_days = Column(Integer, nullable=False, default=3)
    delivery_auto_confirm_days = Column(Integer, nullable=False, default=7)
    tax_invoice_mode = Column(String(30), nullable=False, default=PLATFORM_COMMISSION)
    effective_from = Column(DateTime(timezone=True), nullable=False, index=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class TaxInvoice(Base):
    __tablename__ = "tax_invoices"
    __table_args__ = (
        Index(
            "uq_tax_invoices_issued_platform_settlement", "settlement_id",
            unique=True, postgresql_where=_ISSUED_PLATFORM, sqlite_where=_ISSUED_PLATFORM,
        ),
        Index(
            "uq_tax_invoices_issued_seller_payment", "payment_id",
            unique=True, postgresql_where=_ISSUED_SELLER, sqlite_where=_ISSUED_SELLER,
        ),
    )

    id = Column(Integer, primary_key=True)
    settlement_id = Column(Integer, ForeignKey("settlements.id"), nullable=True, index=True)
    payment_id = Column(Integer, ForeignKey("payments.id"), nullable=True, index=True)
    issuer_type = Column(String(30), nullable=False)
    issuer_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)  # None = 플랫폼
    recipient_user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    supply_amount = Column(BigInteger, nullable=False)
    vat_amount = Column(BigInteger, nullable=False)
    total_amount = Column(BigInteger, nullable=False)
    supply_date = Column(Date, nullable=True)  # 작성일자
    nts_confirm_num = Column(String(32), nullable=True, unique=True)  # 발행이 끝나면 채운다
    provider = Column(String(30), nullable=False, default="sandbox")
    provider_ref = Column(String(64), nullable=True, unique=True)  # 우리가 붙인 요청 번호
    provider_key = Column(String(200), nullable=True, index=True)  # 발행 서비스가 준 식별 키
    provider_message = Column(String(300), nullable=True)  # 실패 이유나 처리 상태
    status = Column(String(20), nullable=False, default=ISSUED, index=True)
    issued_at = Column(DateTime(timezone=True), nullable=False)  # 발행 중이면 요청한 시각
    created_at = Column(DateTime(timezone=True), server_default=func.now())
