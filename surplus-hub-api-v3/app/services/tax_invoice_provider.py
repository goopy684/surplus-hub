"""세금계산서 발행 어댑터. 지금은 국세청에 전송하지 않는 샌드박스만 있다."""

import secrets
from datetime import datetime
from typing import Protocol

from app.core.config import settings


class TaxInvoiceProviderError(Exception):
    """발행 실패 (API 502). 계산서를 저장하면 안 된다."""


class TaxInvoiceProvider(Protocol):
    name: str

    def issue(self, *, issued_at: datetime, supply_amount: int, vat_amount: int, total_amount: int) -> str:
        """발행하고 국세청 승인번호를 돌려준다."""
        ...


class SandboxTaxInvoiceProvider:
    name = "sandbox"

    def issue(self, *, issued_at: datetime, supply_amount: int, vat_amount: int, total_amount: int) -> str:
        # 국세청 승인번호 형식: YYYYMMDD + 16자리 = 24자리 숫자
        return f"{issued_at:%Y%m%d}{secrets.randbelow(10**16):016d}"


def get_tax_invoice_provider() -> TaxInvoiceProvider:
    if settings.TAX_INVOICE_PROVIDER != "sandbox":
        raise TaxInvoiceProviderError("지원하지 않는 세금계산서 공급자입니다 (TAX_INVOICE_PROVIDER)")
    return SandboxTaxInvoiceProvider()
