"""판매자 정산금 지급 어댑터.

sandbox는 외부 호출 없이 바로 지급 완료로 응답한다(실제 송금 없음).
실제 지급은 토스 지급대행 계약과 보안 키 발급 뒤에 붙인다. 그 전에는 production에서 항상 거절한다.
"""

from dataclasses import dataclass
from typing import Protocol

from app.core.config import settings
from app.models import payment as m


class PayoutProviderError(Exception):
    """지급 요청이 접수되지 않았다. 돈은 나가지 않았다."""


@dataclass(frozen=True)
class PayoutRequest:
    ref: str
    amount: int
    bank_code: str
    account_number: str
    holder_name: str


class PayoutProvider(Protocol):
    def request(self, payout: PayoutRequest) -> str:
        """접수 결과. PAYING이면 최종 결과는 payout.changed 웹훅으로 온다."""
        ...


class SandboxPayoutProvider:
    def request(self, payout: PayoutRequest) -> str:
        return m.COMPLETED


def get_payout_provider() -> PayoutProvider:
    if settings.PG_MODE == "sandbox":
        return SandboxPayoutProvider()
    raise PayoutProviderError("지급대행이 아직 연결되지 않았습니다")
