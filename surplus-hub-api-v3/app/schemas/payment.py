"""결제·정산·세금계산서 요청/응답 스키마. 외부 계약은 camelCase."""

from datetime import date, datetime
from decimal import Decimal
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictInt
from pydantic.alias_generators import to_camel


class _Camel(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel, populate_by_name=True, from_attributes=True, str_strip_whitespace=True,
    )


# ─── 요청 ────────────────────────────────────────────────────────────────────

class PaymentPrepare(_Camel):
    transaction_id: int
    amount: StrictInt


class PaymentConfirm(_Camel):
    order_id: str = Field(..., min_length=1, max_length=64)
    payment_key: str = Field(..., min_length=1, max_length=200)
    amount: StrictInt


class PaymentCancel(_Camel):
    order_id: str = Field(..., min_length=1, max_length=64)
    reason: str = Field("구매자 취소", min_length=1, max_length=200)


class PaymentDeliver(_Camel):
    delivery_type: Literal["DIRECT", "DELIVERY"]


class PaymentDispute(_Camel):
    reason: str = Field(..., min_length=1, max_length=1000)


class DisputeResolve(_Camel):
    resolution: Literal["REFUNDED", "CONFIRMED"]
    note: Optional[str] = Field(None, max_length=200)


class CommissionSettingUpdate(_Camel):
    """보낸 필드만 바꾼다. 나머지는 현재 설정을 이어받는다."""

    rate: Decimal = Field(None, ge=0, le=100, max_digits=5, decimal_places=2)
    min_amount: int = Field(None, ge=0, le=1_000_000_000)
    settlement_cycle: Literal["WEEKLY_THU"] = None
    direct_auto_confirm_days: int = Field(None, ge=1, le=90)
    delivery_auto_confirm_days: int = Field(None, ge=1, le=90)
    tax_invoice_mode: Literal["PLATFORM_COMMISSION", "SELLER_DIRECT"] = None


class TaxInvoiceIssue(_Camel):
    issuer_type: Literal["PLATFORM_COMMISSION", "SELLER_DIRECT"]
    settlement_id: Optional[int] = None
    payment_id: Optional[int] = None


# ─── 응답 ────────────────────────────────────────────────────────────────────

class PaymentOut(_Camel):
    id: int
    transaction_id: int
    buyer_id: int
    seller_id: int
    order_id: str
    amount: int
    commission_rate: float
    commission_amount: int
    pg_provider: str
    status: str
    delivery_type: Optional[str]
    dispute_reason: Optional[str]
    settlement_id: Optional[int]
    paid_at: Optional[datetime]
    delivered_at: Optional[datetime]
    auto_confirm_due_at: Optional[datetime]
    confirmed_at: Optional[datetime]
    settled_at: Optional[datetime]
    cancelled_at: Optional[datetime]
    created_at: Optional[datetime]


class CommissionSettingOut(_Camel):
    rate: float
    min_amount: int
    settlement_cycle: str
    direct_auto_confirm_days: int
    delivery_auto_confirm_days: int
    tax_invoice_mode: str
    effective_from: Optional[datetime]


class SettlementOut(_Camel):
    id: int
    seller_id: int
    seller_name: Optional[str] = None
    period_start: date
    period_end: date
    total_amount: int
    commission_amount: int
    net_amount: int
    payment_count: int
    status: str
    processed_by: Optional[int]
    processed_at: Optional[datetime]
    created_at: Optional[datetime]
    platform_invoice_num: Optional[str] = None  # 발행된 플랫폼 수수료 계산서 승인번호


class TaxInvoiceOut(_Camel):
    id: int
    settlement_id: Optional[int]
    payment_id: Optional[int]
    issuer_type: str
    issuer_user_id: Optional[int]
    recipient_user_id: int
    supply_amount: int
    vat_amount: int
    total_amount: int
    nts_confirm_num: str
    provider: str
    status: str
    issued_at: datetime
