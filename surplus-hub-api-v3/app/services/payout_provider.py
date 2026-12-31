"""판매자 정산금 지급 어댑터.

sandbox는 외부 호출 없이 바로 등록·지급 완료로 응답한다(실제 송금 없음).
production은 토스 지급대행 계약 뒤 TOSS_PAYOUTS_ENABLED=true로 켠다. 그 전에는 항상 거절한다.
"""

from dataclasses import dataclass
from typing import Optional, Protocol

from app.core.config import settings
from app.models import payment as m


class PayoutProviderError(Exception):
    """요청이 접수되지 않았다. 돈은 나가지 않았다."""


class PayoutResultUnknown(Exception):
    """요청이 접수됐는지 알 수 없다(시간 초과 등). 실패로 처리하면 같은 돈을 두 번 보낼 수 있다."""


@dataclass(frozen=True)
class SellerProfile:
    """지급대행에 등록할 판매자. company_name이 없으면 개인이다."""

    ref: str
    business_type: str
    email: str
    phone: str
    bank_code: str
    account_number: str
    holder_name: str
    company_name: Optional[str] = None
    representative_name: Optional[str] = None
    business_number: Optional[str] = None


@dataclass(frozen=True)
class ProviderSeller:
    id: str
    status: str  # m.SELLER_*


@dataclass(frozen=True)
class PayoutRequest:
    ref: str
    seller_id: str  # 지급대행이 발급한 판매자 id
    amount: int


@dataclass(frozen=True)
class PayoutResult:
    """status는 PAYING, COMPLETED, FAILED. PAYING이면 최종 결과는 payout.changed 웹훅으로 온다."""

    status: str
    id: Optional[str] = None
    reason: Optional[str] = None


class PayoutProvider(Protocol):
    def save_seller(self, profile: SellerProfile, seller_id: Optional[str] = None) -> ProviderSeller:
        """seller_id가 있으면 그 판매자의 정보를 고치고, 없으면 새로 등록한다."""
        ...

    def request(self, payout: PayoutRequest) -> PayoutResult: ...

    def lookup(self, ref: str, payout_id: Optional[str]) -> Optional[PayoutResult]:
        """지급 요청의 현재 상태. 접수된 요청이 없으면 None."""
        ...


class SandboxPayoutProvider:
    def save_seller(self, profile: SellerProfile, seller_id: Optional[str] = None) -> ProviderSeller:
        return ProviderSeller(id=seller_id or f"sandbox-{profile.ref}", status=m.SELLER_APPROVED)

    def request(self, payout: PayoutRequest) -> PayoutResult:
        return PayoutResult(m.COMPLETED, id=f"sandbox-{payout.ref}")

    def lookup(self, ref: str, payout_id: Optional[str]) -> Optional[PayoutResult]:
        return PayoutResult(m.COMPLETED, id=payout_id) if payout_id else None


def get_payout_provider() -> PayoutProvider:
    if settings.PG_MODE == "sandbox":
        return SandboxPayoutProvider()
    if settings.toss_payouts_ready:
        from app.services.toss_payouts import TossPayoutProvider

        return TossPayoutProvider()
    raise PayoutProviderError("지급대행이 아직 연결되지 않았습니다")
