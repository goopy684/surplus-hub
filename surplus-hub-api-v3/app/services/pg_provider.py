"""PG(결제대행) 어댑터.

PG_MODE=sandbox는 외부 호출 없이 승인·취소를 흉내 낸다(과금 없음).
실 API 호출은 PG_MODE=production이고 TOSS_SECRET_KEY가 있을 때만 나간다.
"""

import base64
import hashlib
import hmac
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional, Protocol
from urllib.parse import quote

import httpx

from app.core.config import settings
from app.models import payment as m

TOSS_API_BASE = "https://api.tosspayments.com/v1/payments"
WEBHOOK_TOLERANCE_SECONDS = 300


class PGProviderError(Exception):
    """PG가 요청을 거절했거나 응답을 확인할 수 없음 (API 502). 결제 상태를 바꾸면 안 된다."""


DONE = "DONE"
WAITING_FOR_DEPOSIT = "WAITING_FOR_DEPOSIT"  # 가상계좌 발급 완료, 입금 전
SANDBOX_VIRTUAL_ACCOUNT_PREFIX = "sandbox-vbank-"
KST = timezone(timedelta(hours=9))

# 토스 Payment.method(한글) → 우리 코드. 없는 수단은 OTHER
_METHODS = {"계좌이체": m.TRANSFER, "가상계좌": m.VIRTUAL_ACCOUNT, "카드": m.CARD, "간편결제": m.CARD}


@dataclass(frozen=True)
class VirtualAccount:
    bank_code: str
    account_number: str
    due_at: Optional[datetime]


@dataclass(frozen=True)
class PGApproval:
    """승인 결과. status는 DONE 또는 WAITING_FOR_DEPOSIT."""

    status: str
    method: str
    virtual_account: Optional[VirtualAccount] = None


@dataclass(frozen=True)
class RefundAccount:
    bank_code: str
    account_number: str
    holder_name: str


def parse_approval(data: dict) -> PGApproval:
    """토스 Payment 객체에서 우리가 저장하는 값만 뽑는다."""
    raw = data.get("virtualAccount")
    account = None
    if isinstance(raw, dict) and raw.get("accountNumber"):
        account = VirtualAccount(
            bank_code=str(raw.get("bankCode") or ""), account_number=str(raw["accountNumber"]),
            due_at=_parse_kst(raw.get("dueDate")),
        )
    return PGApproval(
        status=str(data.get("status")), method=_METHODS.get(data.get("method"), m.OTHER), virtual_account=account,
    )


def _parse_kst(value: Any) -> Optional[datetime]:
    """토스 dueDate는 시간대 표기가 없는 한국 시간이다."""
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=KST)).astimezone(timezone.utc)


class PGProvider(Protocol):
    name: str

    def confirm(self, *, payment_key: str, order_id: str, amount: int) -> PGApproval: ...

    def cancel(
        self, *, payment_key: str, reason: str, refund_account: Optional[RefundAccount] = None,
    ) -> None: ...

    def get_payment(self, *, payment_key: str) -> Optional[dict]: ...

    def verify_webhook(
        self, raw_body: bytes, signature: str, secret: str, transmission_time: str = "",
    ) -> bool: ...


class TossPaymentsProvider:
    @property
    def name(self) -> str:
        """결제마다 남기는 승인 환경. 모드나 키를 바꾼 뒤 예전 결제를 다른 환경에서 환불하거나 지급하지 않게 한다."""
        if settings.PG_MODE == "sandbox":
            return "sandbox"
        return "tosspayments-test" if (settings.TOSS_SECRET_KEY or "").startswith("test_") else "tosspayments"

    def confirm(self, *, payment_key: str, order_id: str, amount: int) -> PGApproval:
        if self._sandbox():
            return self._sandbox_approval(payment_key)
        # 멱등키: 타임아웃 뒤 재시도해도 이중 승인되지 않는다. 실패한 결제를 같은 주문으로 다시 시도하면
        # paymentKey가 새로 나오므로, 앞선 실패 응답이 되돌아오지 않게 paymentKey로 구분한다
        data = self._post(
            "/confirm", {"paymentKey": payment_key, "orderId": order_id, "amount": amount},
            idempotency_key=f"confirm-{payment_key}",
        )
        approval = parse_approval(data)
        if approval.status not in (DONE, WAITING_FOR_DEPOSIT) or data.get("totalAmount") != amount:
            raise PGProviderError("PG 승인 응답이 주문과 일치하지 않습니다")
        if approval.status == WAITING_FOR_DEPOSIT and approval.virtual_account is None:
            raise PGProviderError("PG 응답에 가상계좌 정보가 없습니다")
        return approval

    @staticmethod
    def _sandbox_approval(payment_key: str) -> PGApproval:
        """sandbox는 결제 키 접두어로 수단을 고른다. 계좌번호는 실제로 쓸 수 없는 값이다."""
        if not payment_key.startswith(SANDBOX_VIRTUAL_ACCOUNT_PREFIX):
            return PGApproval(DONE, m.TRANSFER)
        return PGApproval(WAITING_FOR_DEPOSIT, m.VIRTUAL_ACCOUNT, VirtualAccount(
            bank_code="20", account_number=f"000{uuid.uuid4().int % 10**11:011d}",
            due_at=datetime.now(timezone.utc) + timedelta(days=3),
        ))

    def cancel(
        self, *, payment_key: str, reason: str, refund_account: Optional[RefundAccount] = None,
    ) -> None:
        if self._sandbox():
            return
        body: dict[str, Any] = {"cancelReason": reason}
        idempotency_key = f"cancel-{payment_key}"
        if refund_account:  # 입금된 가상계좌만 필요하다
            account = {
                "bank": refund_account.bank_code, "accountNumber": refund_account.account_number,
                "holderName": refund_account.holder_name,
            }
            body["refundReceiveAccount"] = account
            # 계좌를 고쳐 다시 요청하면 새 요청이어야 한다. 같은 멱등키면 앞선 실패 응답이 돌아온다
            idempotency_key += "-" + hashlib.sha256("|".join(account.values()).encode()).hexdigest()[:16]
        data = self._post(f"/{quote(payment_key, safe='')}/cancel", body, idempotency_key=idempotency_key)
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
