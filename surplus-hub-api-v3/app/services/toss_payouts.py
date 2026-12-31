"""토스페이먼츠 지급대행 v2 연동.

문서: docs.tosspayments.com/guides/v2/payouts, /reference/additional (지급대행)
본문이 있는 POST는 보안 키로 암호화한 JWE(dir, A256GCM)로 보내고, 응답도 같은 방식으로 온다.
보안 키는 웹훅 서명 키와 같은 값(TOSS_WEBHOOK_SECRET)이다.
"""

import base64
import json
import os
import uuid
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Optional
from urllib.parse import quote

import httpx
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.config import settings
from app.models import payment as m
from app.services.payout_provider import (
    PayoutProviderError, PayoutRequest, PayoutResult, PayoutResultUnknown, ProviderSeller, SellerProfile,
)

API_BASE = "https://api.tosspayments.com"
KST = timezone(timedelta(hours=9))
DESCRIPTION = "자투리정산"  # 판매자 통장에 찍히는 적요. 최대 7자
# 바로지급(EXPRESS)은 영업일 08:00~15:00에만 받는다. 처리 시간을 두고 일찍 마감한다
EXPRESS_OPEN, EXPRESS_CLOSE = time(8, 0), time(14, 50)
LIST_LIMIT = 10_000

# Payout.status 중 돈이 나가지 않은 채 끝난 상태
_FAILED = {"FAILED", "CANCELED", "DELETED", "REJECTED", "APPROVAL_REJECTED", "APPROVAL_EXPIRED"}
_FAILED_REASONS = {
    "APPROVAL_REJECTED": "토스 상점관리자에서 지급을 반려했습니다",
    "APPROVAL_EXPIRED": "토스 상점관리자에서 기한 안에 승인하지 않았습니다",
    "CANCELED": "지급 요청이 취소되었습니다",
}


# ─── JWE ─────────────────────────────────────────────────────────────────────

def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def encrypt_jwe(payload: Any, security_key: str) -> str:
    header = _b64(json.dumps({
        "alg": "dir", "enc": "A256GCM",
        "iat": datetime.now(KST).isoformat(timespec="seconds"), "nonce": str(uuid.uuid4()),
    }).encode())
    iv = os.urandom(12)
    body = json.dumps(payload, ensure_ascii=False).encode()
    sealed = AESGCM(bytes.fromhex(security_key)).encrypt(iv, body, header.encode())
    return ".".join([header, "", _b64(iv), _b64(sealed[:-16]), _b64(sealed[-16:])])


def decrypt_jwe(token: str, security_key: str) -> Any:
    """풀 수 없으면 ValueError."""
    parts = token.strip().split(".")
    if len(parts) != 5:
        raise ValueError("JWE 형식이 아닙니다")
    header, _, iv, body, tag = parts
    try:
        plain = AESGCM(bytes.fromhex(security_key)).decrypt(_unb64(iv), _unb64(body) + _unb64(tag), header.encode())
    except InvalidTag as e:
        raise ValueError("JWE를 풀 수 없습니다") from e
    return json.loads(plain)


# ─── 응답 해석 ───────────────────────────────────────────────────────────────

def payout_result(payout: dict) -> PayoutResult:
    """토스 Payout 객체(응답과 payout.changed 웹훅 공용)를 우리 정산 상태로 바꾼다."""
    status, payout_id = payout.get("status"), payout.get("id")
    payout_id = payout_id if isinstance(payout_id, str) else None
    if status == "COMPLETED":
        return PayoutResult(m.COMPLETED, id=payout_id)
    if status in _FAILED:
        error = payout.get("error")
        message = error.get("message") if isinstance(error, dict) else None
        return PayoutResult(m.FAILED, id=payout_id, reason=str(message or _FAILED_REASONS.get(status) or status))
    return PayoutResult(m.PAYING, id=payout_id)


def payout_schedule(now: datetime) -> dict[str, str]:
    """지금 바로 보낼 수 있으면 EXPRESS, 아니면 다음 평일로 예약한다.

    공휴일은 토스가 오류로 돌려준다. 그 정산은 지급 실패로 남고 영업일에 다시 지급하면 된다.
    """
    local = now.astimezone(KST)
    if local.weekday() < 5 and EXPRESS_OPEN <= local.time() < EXPRESS_CLOSE:
        return {"scheduleType": "EXPRESS"}
    day: date = local.date() + timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return {"scheduleType": "SCHEDULED", "payoutDate": day.isoformat()}


def _seller_body(profile: SellerProfile) -> dict:
    contact = {"email": profile.email, "phone": profile.phone}
    if profile.business_type == m.INDIVIDUAL:
        who = {"individual": {"name": profile.holder_name, **contact}}
    else:
        who = {"company": {
            "name": profile.company_name, "representativeName": profile.representative_name,
            "businessRegistrationNumber": profile.business_number, **contact,
        }}
    return {**who, "account": {
        "bankCode": profile.bank_code, "accountNumber": profile.account_number, "holderName": profile.holder_name,
    }}


class TossPayoutProvider:
    def save_seller(self, profile: SellerProfile, seller_id: Optional[str] = None) -> ProviderSeller:
        body = _seller_body(profile)
        if seller_id:
            path = f"/v2/sellers/{quote(seller_id, safe='')}"
        else:
            path, body = "/v2/sellers", {"refSellerId": profile.ref, "businessType": profile.business_type, **body}
        seller = self._post(path, body)
        if not isinstance(seller.get("id"), str) or not isinstance(seller.get("status"), str):
            raise PayoutResultUnknown("셀러 등록 응답 형식이 올바르지 않습니다")
        return ProviderSeller(id=seller["id"], status=seller["status"])

    def request(self, payout: PayoutRequest) -> PayoutResult:
        listed = self._post("/v2/payouts", [{
            "refPayoutId": payout.ref, "destination": payout.seller_id,
            **payout_schedule(datetime.now(timezone.utc)),
            "amount": {"currency": "KRW", "value": payout.amount}, "transactionDescription": DESCRIPTION,
        }], idempotency_key=payout.ref)
        found = _find(listed, payout.ref)
        if found is None:
            raise PayoutResultUnknown("지급 요청 응답에 요청한 건이 없습니다")
        return payout_result(found)

    def lookup(self, ref: str, payout_id: Optional[str]) -> Optional[PayoutResult]:
        if payout_id:
            return payout_result(self._get(f"/v2/payouts/{quote(payout_id, safe='')}"))
        # 요청 응답을 받지 못해 id를 모른다. 목록에서 우리가 붙인 번호로 찾는다
        cursor: Optional[str] = None
        while True:
            listed = self._get("/v2/payouts", {"limit": LIST_LIMIT, **({"startingAfter": cursor} if cursor else {})})
            found = _find(listed, ref)
            if found is not None:
                return payout_result(found)
            following = listed.get("nextCursor")
            if not listed.get("hasMore"):
                return None
            if not isinstance(following, str) or following == cursor:
                raise PayoutResultUnknown("지급 목록을 끝까지 읽지 못했습니다")
            cursor = following

    # ── HTTP ──

    def _post(self, path: str, body: Any, idempotency_key: Optional[str] = None) -> dict:
        headers = {"Content-Type": "text/plain", "TossPayments-api-security-mode": "ENCRYPTION"}
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        return self._send("POST", path, headers=headers, content=encrypt_jwe(body, settings.TOSS_WEBHOOK_SECRET))

    def _get(self, path: str, params: Optional[dict] = None) -> dict:
        try:
            return self._send("GET", path, params=params)
        except PayoutProviderError as e:  # 조회 실패는 지급 실패가 아니다
            raise PayoutResultUnknown(str(e)) from e

    @staticmethod
    def _send(method: str, path: str, **kwargs: Any) -> dict:
        """entityBody를 돌려준다. 4xx는 거절(PayoutProviderError), 나머지 실패는 결과를 모르는 것으로 본다."""
        try:
            response = httpx.request(
                method, API_BASE + path, auth=(settings.TOSS_SECRET_KEY, ""), timeout=30, **kwargs,
            )
        except httpx.HTTPError as e:
            raise PayoutResultUnknown("토스 지급대행이 응답하지 않습니다") from e
        try:
            text = response.text.strip()
            data = json.loads(text) if text.startswith("{") else decrypt_jwe(text, settings.TOSS_WEBHOOK_SECRET)
        except ValueError:
            data = None
        data = data if isinstance(data, dict) else {}
        # 408·409는 같은 요청이 처리 중일 수 있다
        if 400 <= response.status_code < 500 and response.status_code not in (408, 409):
            error = data.get("error")
            message = error.get("message") if isinstance(error, dict) else None
            raise PayoutProviderError(str(message or f"토스 지급대행 요청이 거절되었습니다 ({response.status_code})"))
        if response.status_code != 200 or not isinstance(data.get("entityBody"), dict):
            raise PayoutResultUnknown(f"토스 지급대행 응답을 확인할 수 없습니다 ({response.status_code})")
        return data["entityBody"]


def _find(listed: dict, ref: str) -> Optional[dict]:
    items = listed.get("items")
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict) and item.get("refPayoutId") == ref:
            return item
    return None
