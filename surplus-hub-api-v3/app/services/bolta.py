"""볼타(bolta.io) 세금계산서 연동.

문서: docs.bolta.io/api-reference/tax-invoice-issuance/issue-tax-invoice,
      docs.bolta.io/docs/api-introduction/webhook-events
발행 요청은 바로 끝나지 않는다. 응답으로 issuanceKey를 받고, 국세청 승인번호는 발행이 끝난 뒤 조회로 받는다.
"""

import base64
import binascii
import hashlib
import hmac
import time
from typing import Any, Optional
from urllib.parse import quote

import httpx

from app.core.config import settings
from app.models import payment as m
from app.services.tax_invoice_provider import (
    InvoiceRequest, InvoiceResult, TaxInvoiceProviderError, TaxInvoiceResultUnknown,
)

API_BASE = "https://xapi.bolta.io"
WEBHOOK_TOLERANCE_SECONDS = 300
ADDRESS_MAX = 150


def verify_webhook(raw: bytes, event_id: str, timestamp: str, signature: str, secret: str) -> bool:
    """Standard Webhooks 서명: v1,base64(HMAC-SHA256(비밀 키, "{id}.{timestamp}.{원문}"))"""
    try:
        key = base64.b64decode(secret.removeprefix("whsec_"), validate=True)
        if abs(time.time() - int(timestamp)) > WEBHOOK_TOLERANCE_SECONDS:
            return False
    except (binascii.Error, ValueError):
        return False
    expected = base64.b64encode(
        hmac.new(key, f"{event_id}.{timestamp}.".encode() + raw, hashlib.sha256).digest()
    )
    # 키를 바꾸는 동안에는 서명이 공백으로 구분되어 여러 개 온다
    return any(
        hmac.compare_digest(expected, candidate.removeprefix("v1,").encode())
        for candidate in signature.split() if candidate.startswith("v1,")
    )


class BoltaTaxInvoiceProvider:
    name = "bolta"

    def issue(self, request: InvoiceRequest) -> InvoiceResult:
        recipient = request.recipient
        if recipient is None:
            raise TaxInvoiceProviderError("판매자 명의 세금계산서는 판매자의 인증서가 있어야 해서 아직 발행할 수 없습니다")
        written = request.supply_date.isoformat()
        response = self._send("POST", "/v1/taxInvoices/issue", headers={"Bolta-Client-Reference-Id": request.ref}, json={
            "date": written, "purpose": "RECEIPT", "taxType": "TAXABLE",  # 수수료는 정산할 때 이미 받았다
            "supplier": {
                "identificationNumber": settings.PLATFORM_BUSINESS_NUMBER,
                "organizationName": settings.PLATFORM_COMPANY_NAME,
                "representativeName": settings.PLATFORM_REPRESENTATIVE,
                "address": settings.PLATFORM_ADDRESS,
                "manager": {"email": settings.PLATFORM_INVOICE_EMAIL},
            },
            "supplied": {
                "identificationNumber": recipient.business_number,
                "organizationName": recipient.company_name,
                "representativeName": recipient.representative_name,
                "address": recipient.address if recipient.address and len(recipient.address) <= ADDRESS_MAX else None,
                "managers": [{"email": recipient.email}],
            },
            "items": [{
                "date": written, "name": request.item_name,
                "supplyCost": request.supply_amount, "tax": request.vat_amount,
            }],
        })
        if 400 <= response.status_code < 500 and response.status_code not in (408, 409):
            message = _json(response).get("message")
            raise TaxInvoiceProviderError(str(message or f"볼타가 발행 요청을 거절했습니다 ({response.status_code})"))
        key = _json(response).get("issuanceKey")
        if response.status_code != 200 or not isinstance(key, str) or not key:
            raise TaxInvoiceResultUnknown(f"볼타 발행 응답을 확인할 수 없습니다 ({response.status_code})")
        return InvoiceResult(m.ISSUING, key=key)

    def lookup(self, ref: str, key: Optional[str]) -> Optional[InvoiceResult]:
        accepted = self._send("GET", "/v1/taxInvoices/issue/status", params={"clientReferenceId": ref})
        body = _json(accepted)
        if accepted.status_code == 200 and isinstance(body.get("issuanceKey"), str):
            key = key or body["issuanceKey"]
        elif accepted.status_code != 400 or body.get("code") != "INVALID_REQUEST":
            raise TaxInvoiceResultUnknown(f"볼타 발행 상태를 확인할 수 없습니다 ({accepted.status_code})")
        if not key:
            return None

        invoice = self._send("GET", f"/v1/taxInvoices/{quote(key, safe='')}")
        number = _json(invoice).get("ntsTransactionId")
        if invoice.status_code == 200 and isinstance(number, str) and 0 < len(number) <= 32:
            return InvoiceResult(m.ISSUED, key=key, confirm_num=number)
        if invoice.status_code not in (400, 404):
            raise TaxInvoiceResultUnknown(f"볼타 계산서를 조회할 수 없습니다 ({invoice.status_code})")
        # 발행이 끝난 계산서만 조회된다. 실패도 여기서 구분할 수 없어 웹훅을 기다리며 상태 문구만 남긴다
        message = body.get("message")
        return InvoiceResult(m.ISSUING, key=key, message=message if isinstance(message, str) else None)

    @staticmethod
    def _send(method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            return httpx.request(method, API_BASE + path, auth=(settings.BOLTA_API_KEY, ""), timeout=30, **kwargs)
        except httpx.HTTPError as e:
            raise TaxInvoiceResultUnknown("볼타가 응답하지 않습니다") from e


def _json(response: httpx.Response) -> dict:
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}
