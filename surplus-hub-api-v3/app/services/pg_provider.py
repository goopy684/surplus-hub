"""PG(결제대행) 어댑터.

PG_MODE=sandbox는 외부 호출 없이 승인·취소를 흉내 낸다(과금 없음).
실 API 호출은 PG_MODE=production이고 TOSS_SECRET_KEY가 있을 때만 나간다.
"""

import base64
import hashlib
import hmac
from datetime import datetime, timezone
from typing import Any, Callable, Optional, Protocol
from urllib.parse import quote

import httpx

from app.core.config import settings

TOSS_API_BASE = "https://api.tosspayments.com/v1/payments"
WEBHOOK_TOLERANCE_SECONDS = 300


class PGProviderError(Exception):
    """PG가 요청을 거절했거나 응답을 확인할 수 없음 (API 502). 결제 상태를 바꾸면 안 된다."""


class PGProvider(Protocol):
    name: str

    def confirm(self, *, payment_key: str, order_id: str, amount: int) -> None: ...

    def cancel(self, *, payment_key: str, reason: str) -> None: ...

    def get_payment(self, *, payment_key: str) -> Optional[dict]: ...

    def verify_webhook(
        self, raw_body: bytes, signature: str, secret: str, transmission_time: str = "",
    ) -> bool: ...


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

    def get_payment(self, *, payment_key: str) -> Optional[dict]:
        """결제 단건 조회. sandbox에는 조회할 원본이 없어 None."""
        if self._sandbox():
            return None
        return self._send(httpx.get, f"/{quote(payment_key, safe='')}")

    def verify_webhook(
        self, raw_body: bytes, signature: str, secret: str, transmission_time: str = "",
    ) -> bool:
        """토스 규격: HMAC-SHA256(보안 키, "{원문}:{전송 시각}")을 `v1:<base64>` 목록과 비교한다.

        보안 키 교체 중에는 서명이 쉼표로 여러 개 온다. 하나라도 맞으면 통과한다.
        """
        if not (signature and secret and transmission_time):
            return False
        try:
            sent_at = datetime.fromisoformat(transmission_time)  # Python 3.11+는 끝의 Z도 읽는다
        except ValueError:
            return False
        if sent_at.tzinfo is None:
            return False
        if abs((datetime.now(timezone.utc) - sent_at).total_seconds()) > WEBHOOK_TOLERANCE_SECONDS:
            return False  # 재전송 공격 방지

        message = raw_body + b":" + transmission_time.encode("utf-8")
        expected = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).digest()
        for part in signature.split(","):
            part = part.strip()
            if not part.startswith("v1:"):
                continue
            try:
                decoded = base64.b64decode(part[3:], validate=True)
            except ValueError:  # binascii.Error 포함
                continue
            if hmac.compare_digest(expected, decoded):
                return True
        return False

    @staticmethod
    def _sandbox() -> bool:
        if settings.PG_MODE == "sandbox":
            return True
        if settings.PG_MODE != "production" or not settings.TOSS_SECRET_KEY:
            raise PGProviderError("PG 설정이 올바르지 않습니다 (PG_MODE / TOSS_SECRET_KEY)")
        return False

    def _post(self, path: str, body: dict, *, idempotency_key: str) -> dict:
        return self._send(httpx.post, path, json=body, headers={"Idempotency-Key": idempotency_key})

    @staticmethod
    def _send(method: Callable[..., httpx.Response], path: str, **kwargs: Any) -> dict:
        try:
            response = method(TOSS_API_BASE + path, auth=(settings.TOSS_SECRET_KEY, ""), timeout=30, **kwargs)
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as e:
            raise PGProviderError("PG 요청에 실패했습니다") from e
        if not isinstance(data, dict):
            raise PGProviderError("PG 응답 형식이 올바르지 않습니다")
        return data


pg_provider: PGProvider = TossPaymentsProvider()
