"""PG(결제대행) 어댑터.

PG_MODE=sandbox는 외부 호출 없이 승인·취소를 흉내 낸다(과금 없음).
실 API 호출은 PG_MODE=production이고 TOSS_SECRET_KEY가 있을 때만 나간다.
"""

import hashlib
import hmac
from typing import Protocol
from urllib.parse import quote

import httpx

from app.core.config import settings

TOSS_API_BASE = "https://api.tosspayments.com/v1/payments"


class PGProviderError(Exception):
    """PG가 요청을 거절했거나 응답을 확인할 수 없음 (API 502). 결제 상태를 바꾸면 안 된다."""


class PGProvider(Protocol):
    name: str

    def confirm(self, *, payment_key: str, order_id: str, amount: int) -> None: ...

    def cancel(self, *, payment_key: str, reason: str) -> None: ...

    def verify_webhook(self, raw_body: bytes, signature: str, secret: str) -> bool: ...


class TossPaymentsProvider:
    name = "tosspayments"

    def confirm(self, *, payment_key: str, order_id: str, amount: int) -> None:
        if self._sandbox():
            return
        # 멱등키: 타임아웃 뒤 재시도해도 이중 승인되지 않는다
        data = self._post(
            "/confirm", {"paymentKey": payment_key, "orderId": order_id, "amount": amount},
            idempotency_key=f"confirm-{order_id}",
        )
        if data.get("status") != "DONE" or data.get("totalAmount") != amount:
            raise PGProviderError("PG 승인 응답이 주문과 일치하지 않습니다")

    def cancel(self, *, payment_key: str, reason: str) -> None:
        if self._sandbox():
            return
        data = self._post(
            f"/{quote(payment_key, safe='')}/cancel", {"cancelReason": reason},
            idempotency_key=f"cancel-{payment_key}",
        )
        if data.get("status") != "CANCELED":
            raise PGProviderError("PG 취소가 완료되지 않았습니다")

    def verify_webhook(self, raw_body: bytes, signature: str, secret: str) -> bool:
        """원문 바이트의 HMAC-SHA256(hex)을 상수시간으로 비교한다."""
        expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected.encode(), signature.encode())

    @staticmethod
    def _sandbox() -> bool:
        if settings.PG_MODE == "sandbox":
            return True
        if settings.PG_MODE != "production" or not settings.TOSS_SECRET_KEY:
            raise PGProviderError("PG 설정이 올바르지 않습니다 (PG_MODE / TOSS_SECRET_KEY)")
        return False

    @staticmethod
    def _post(path: str, body: dict, *, idempotency_key: str) -> dict:
        try:
            response = httpx.post(
                TOSS_API_BASE + path, json=body, auth=(settings.TOSS_SECRET_KEY, ""),
                headers={"Idempotency-Key": idempotency_key}, timeout=30,
            )
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as e:
            raise PGProviderError("PG 요청에 실패했습니다") from e
        if not isinstance(data, dict):
            raise PGProviderError("PG 응답 형식이 올바르지 않습니다")
        return data


pg_provider: PGProvider = TossPaymentsProvider()
