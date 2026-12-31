"""결제·정산·세금계산서 요청/응답 스키마. 외부 계약은 camelCase."""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal, Optional

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, StrictInt, model_validator
from pydantic.alias_generators import to_camel

from app.core.banks import BANKS, bank_name


class _Camel(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel, populate_by_name=True, from_attributes=True, str_strip_whitespace=True,
    )


def _known_bank(code: str) -> str:
    if code not in BANKS:
        raise ValueError("지원하지 않는 은행입니다")
    return code


def _digits(value):
    return value.replace("-", "").replace(" ", "") if isinstance(value, str) else value


BankCode = Annotated[str, AfterValidator(_known_bank)]
# 토스 지급대행 계좌번호는 숫자 최대 14자리
AccountNumber = Annotated[str, BeforeValidator(_digits), Field(pattern=r"^[0-9]{7,14}$")]
PhoneNumber = Annotated[str, BeforeValidator(_digits), Field(pattern=r"^0[0-9]{8,10}$")]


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


class RefundAccountUpdate(_Camel):
    bank_code: BankCode
    account_number: AccountNumber
    holder_name: str = Field(..., min_length=1, max_length=50)


class PayoutAccountUpdate(_Camel):
    business_type: Literal["INDIVIDUAL", "INDIVIDUAL_BUSINESS", "CORPORATE"]
    business_number: Optional[str] = Field(None, max_length=20)
    company_name: Optional[str] = Field(None, max_length=100)
    representative_name: Optional[str] = Field(None, max_length=100)
    business_address: Optional[str] = Field(None, max_length=200)
    phone: PhoneNumber
    bank_code: BankCode
    account_number: AccountNumber
    holder_name: str = Field(..., min_length=1, max_length=50)

    @model_validator(mode="after")
    def _business_fields(self):
        if self.business_type != "INDIVIDUAL" and not (
            self.business_number and self.company_name and self.representative_name and self.business_address
        ):
            raise ValueError("사업자는 사업자등록번호, 상호, 대표자명, 사업장 주소가 필요합니다")
        return self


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

class PaymentConfigOut(_Camel):
    """결제 화면이 무엇을 보여줄지 정하는 공개 설정. 비밀 값은 넣지 않는다."""

    enabled: bool
    limited: bool  # 일부 거래에만 열었다. 거래마다 쓸 수 있는지는 거래의 paymentAvailable로 안다
    mode: str
    client_key: Optional[str]
    methods: list[str]
    direct_auto_confirm_days: int
    delivery_auto_confirm_days: int


class VirtualAccountOut(_Camel):
    bank_name: str
    account_number: str
    due_at: Optional[datetime]


class PayoutAccountOut(_Camel):
    business_type: str
    business_number: Optional[str] = None
    company_name: Optional[str]
    representative_name: Optional[str]
    business_address: Optional[str]
    phone: str
    bank_code: str
    bank_name: str
    account_last4: str
    holder_name: str
    # 지급대행 심사 상태와 등록 실패 이유. 아직 등록하지 않았으면 둘 다 비어 있다
    provider_status: Optional[str]
    provider_error: Optional[str]
    updated_at: Optional[datetime]


class SellerInfoOut(_Camel):
    """결제 전에 구매자에게 보여줄 판매자 정보. 개인 판매자의 신원 정보는 넣지 않는다."""

    registered: bool
    business_type: Optional[str] = None
    company_name: Optional[str] = None
    representative_name: Optional[str] = None
    business_number: Optional[str] = None
    business_address: Optional[str] = None
    phone: Optional[str] = None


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
    method: Optional[str]
    # 입금할 계좌는 구매자에게만, 환불 계좌는 등록 여부만 보여준다
    virtual_account: Optional[VirtualAccountOut] = None
    refund_account_registered: bool = False
    material_title: Optional[str] = None
    buyer_name: Optional[str] = None
    seller_name: Optional[str] = None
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


def payment_out(payment, *, viewer_id: Optional[int] = None) -> PaymentOut:
    extra: dict = {"refund_account_registered": bool(payment.refund_account_enc)}
    if payment.virtual_account_number and viewer_id == payment.buyer_id:
        extra["virtual_account"] = VirtualAccountOut(
            bank_name=bank_name(payment.virtual_bank_code) or "", account_number=payment.virtual_account_number,
            due_at=payment.deposit_due_at,
        )
    tx = payment.transaction
    if tx is not None:
        extra.update(
            material_title=tx.material.title if tx.material else None,
            buyer_name=tx.buyer.name if tx.buyer else None, seller_name=tx.seller.name if tx.seller else None,
        )
    return PaymentOut.model_validate(payment).model_copy(update=extra)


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
    bank_name: Optional[str]
    account_number: Optional[str]  # 끝 4자리만 남긴 표시용 값
    payout_account_registered: bool = False
    payout_requested_at: Optional[datetime]
    payout_failure_reason: Optional[str]
    processed_by: Optional[int]
    processed_at: Optional[datetime]
    created_at: Optional[datetime]
    seller_business_type: Optional[str] = None  # 개인에게는 수수료 계산서를 발행하지 않는다
    platform_invoice_num: Optional[str] = None  # 발행된 플랫폼 수수료 계산서 승인번호
    platform_invoice_status: Optional[str] = None  # 가장 최근 발행 요청의 상태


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
    supply_date: Optional[date]
    nts_confirm_num: Optional[str]
    provider: str
    provider_message: Optional[str]
    status: str
    issued_at: datetime
