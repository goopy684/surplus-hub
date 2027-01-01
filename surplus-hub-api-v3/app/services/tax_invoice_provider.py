"""세금계산서 발행 어댑터.

sandbox는 국세청에 전송하지 않고 형식만 맞춘 승인번호를 돌려준다.
bolta는 볼타 API로 발행한다. 결과는 나중에 웹훅이나 조회로 확정된다.
"""

import secrets
from dataclasses import dataclass
from datetime import date
from typing import Optional, Protocol

from app.core.config import settings
from app.models import payment as m


class TaxInvoiceProviderError(Exception):
    """발행 요청이 접수되지 않았다. 고쳐서 다시 발행할 수 있다."""


class TaxInvoiceResultUnknown(Exception):
    """요청이 접수됐는지 알 수 없다(시간 초과 등). 바로 다시 발행하면 계산서가 두 장 나갈 수 있다."""


@dataclass(frozen=True)
class InvoiceRecipient:
    business_number: str
    company_name: str
    representative_name: str
    email: str
    address: Optional[str] = None


@dataclass(frozen=True)
class InvoiceRequest:
    ref: str  # 우리가 붙이는 요청 번호. 시도마다 새로 만든다
    supply_date: date  # 작성일자
    supply_amount: int
    vat_amount: int
    item_name: str
    recipient: Optional[InvoiceRecipient]  # None이면 판매자 명의(SELLER_DIRECT) 계산서


@dataclass(frozen=True)
class InvoiceResult:
    """status는 ISSUING, ISSUED, FAILED. ISSUED일 때만 confirm_num(국세청 승인번호)이 있다."""

    status: str
    key: Optional[str] = None
    confirm_num: Optional[str] = None
    message: Optional[str] = None


class TaxInvoiceProvider(Protocol):
    name: str

    def issue(self, request: InvoiceRequest) -> InvoiceResult: ...

    def lookup(self, ref: str, key: Optional[str]) -> Optional[InvoiceResult]:
        """발행 요청의 현재 상태. 접수된 요청이 없으면 None."""
        ...


class SandboxTaxInvoiceProvider:
    name = "sandbox"

    def issue(self, request: InvoiceRequest) -> InvoiceResult:
        # 국세청 승인번호 형식: YYYYMMDD + 16자리 = 24자리 숫자
        number = f"{request.supply_date:%Y%m%d}{secrets.randbelow(10**16):016d}"
        return InvoiceResult(m.ISSUED, key=f"sandbox-{request.ref}", confirm_num=number)

    def lookup(self, ref: str, key: Optional[str]) -> Optional[InvoiceResult]:
        return None  # 바로 발행되므로 조회할 요청이 남지 않는다


def get_tax_invoice_provider() -> TaxInvoiceProvider:
    """실제 돈이 오간 정산에는 실제 계산서만, 테스트 결제에는 테스트 계산서만 발행한다."""
    if settings.TAX_INVOICE_PROVIDER == "sandbox":
        if settings.real_payments:
            raise TaxInvoiceProviderError("세금계산서 발행 서비스가 아직 연결되지 않았습니다")
        return SandboxTaxInvoiceProvider()
    if settings.TAX_INVOICE_PROVIDER != "bolta":
        raise TaxInvoiceProviderError("지원하지 않는 세금계산서 공급자입니다 (TAX_INVOICE_PROVIDER)")
    if not settings.bolta_ready:
        raise TaxInvoiceProviderError("볼타 키와 플랫폼 사업자 정보(PLATFORM_*)를 모두 설정해야 합니다")
    if settings.BOLTA_API_KEY.startswith("live_") != settings.real_payments:
        raise TaxInvoiceProviderError("볼타 키와 결제 모드가 다릅니다. 실제 결제는 live_ 키, 테스트 결제는 test_ 키를 써야 합니다")
    from app.services.bolta import BoltaTaxInvoiceProvider

    return BoltaTaxInvoiceProvider()
