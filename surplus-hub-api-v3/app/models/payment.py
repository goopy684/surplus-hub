from decimal import Decimal

from sqlalchemy import BigInteger, Column, Date, DateTime, ForeignKey, Index, Integer, Numeric, String, Text, text
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.db.base import Base

# 결제(에스크로) 상태
PENDING = "PENDING"
ESCROW_HELD = "ESCROW_HELD"
DELIVERED = "DELIVERED"
CONFIRMED = "CONFIRMED"
SETTLED = "SETTLED"
DISPUTED = "DISPUTED"
CANCELLED = "CANCELLED"  # 승인 전 취소
REFUNDED = "REFUNDED"  # 승인 후 환불
# 같은 거래의 재결제를 막는 상태. uq_payments_active_transaction 조건과 같아야 한다
ACTIVE_STATUSES = (PENDING, ESCROW_HELD, DELIVERED, CONFIRMED, DISPUTED, SETTLED)

# 정산 상태 (PENDING은 결제와 공용)
COMPLETED = "COMPLETED"

# 세금계산서
ISSUED = "ISSUED"
PLATFORM_COMMISSION = "PLATFORM_COMMISSION"  # 플랫폼→판매자, 정산 단위 수수료
SELLER_DIRECT = "SELLER_DIRECT"  # 판매자→구매자, 결제 단위 거래대금

_ACTIVE_PAYMENT = text(
    "status IN ('PENDING', 'ESCROW_HELD', 'DELIVERED', 'CONFIRMED', 'DISPUTED', 'SETTLED')"
)
_ISSUED_PLATFORM = text("status = 'ISSUED' AND issuer_type = 'PLATFORM_COMMISSION'")
_ISSUED_SELLER = text("status = 'ISSUED' AND issuer_type = 'SELLER_DIRECT'")


class Settlement(Base):
    """판매자별 정산 묶음. 집계 시 PENDING, 지급 처리 시 COMPLETED."""

    __tablename__ = "settlements"
    __table_args__ = (Index("ix_settlements_period", "period_start", "period_end"),)

    id = Column(Integer, primary_key=True)
    seller_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    period_start = Column(Date, nullable=False)
    period_end = Column(Date, nullable=False)
    total_amount = Column(BigInteger, nullable=False)
    commission_amount = Column(BigInteger, nullable=False)
    net_amount = Column(BigInteger, nullable=False)
    payment_count = Column(Integer, nullable=False)
    status = Column(String(20), nullable=False, default=PENDING, index=True)
    bank_name = Column(String(50), nullable=True)
    account_number = Column(String(60), nullable=True)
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
    nts_confirm_num = Column(String(32), nullable=False, unique=True)
    provider = Column(String(30), nullable=False, default="sandbox")
    status = Column(String(20), nullable=False, default=ISSUED, index=True)
    issued_at = Column(DateTime(timezone=True), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
