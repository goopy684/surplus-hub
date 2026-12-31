"""토스 지급대행 연동: 암호화, 판매자 등록, 지급 요청, 결과 확인. 국세청 사업자 상태조회."""

import base64
import json
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import httpx
import pytest

from app.core.config import settings
from app.models.notification import Notification
from app.models.payment import SellerPayoutAccount, Settlement
from app.services import auto_confirm, business_registry
from app.services import payment_service as svc
from app.services.payout_provider import PayoutProviderError, PayoutResultUnknown, get_payout_provider
from app.services.toss_payouts import decrypt_jwe, encrypt_jwe, payout_schedule
from app.tests.api.test_payment_checkout import BUSINESS
from app.tests.api.test_payments import (  # noqa: F401  (fixture 재사용)
    ADMIN, PAY, SECRET, _clean_tables, _process, _settle, _webhook, deal, register_account,
)

KEY = "ab" * 32


class FakeToss:
    """토스 지급대행 서버 흉내. 암호화된 요청을 풀어 보고 같은 방식으로 답한다."""

    def __init__(self, seller_status="APPROVED"):
        self.seller_status, self.sellers, self.payouts, self.calls = seller_status, {}, [], []
        self.fail = None  # (HTTP 상태, 에러) 또는 예외. 한 번만 쓴다
        self.lose_response = False  # 요청은 처리하고 응답은 잃어버린다

    def request(self, method, url, *, auth, timeout, headers=None, content=None, params=None):
        path = url.removeprefix("https://api.tosspayments.com")
        body = None
        if method == "POST":
            assert headers["TossPayments-api-security-mode"] == "ENCRYPTION" and headers["Content-Type"] == "text/plain"
            body = decrypt_jwe(content, KEY)
        assert auth == ("sk", "")
        self.calls.append((method, path, body, headers))
        if self.fail:
            fail, self.fail = self.fail, None
            if isinstance(fail, Exception):
                raise fail
            return self._reply({"error": fail[1]}, status=fail[0], encrypted=method == "POST")
        entity = self._handle(method, path, body, params or {})
        if self.lose_response:
            self.lose_response = False
            raise httpx.ReadTimeout("timeout")
        return self._reply({"version": "2024-06-01", "traceId": "t", "entityBody": entity}, encrypted=method == "POST")

    def _handle(self, method, path, body, params):
        if path.startswith("/v2/sellers"):
            seller_id = path.removeprefix("/v2/sellers").strip("/") or f"seller_{len(self.sellers) + 1}"
            self.sellers[seller_id] = {**self.sellers.get(seller_id, {}), **body}
            return {"id": seller_id, "status": self.seller_status}
        if method == "POST":
            rows = [{**row, "id": f"FPA_{len(self.payouts) + i + 1}", "status": "REQUESTED"} for i, row in enumerate(body)]
            self.payouts += rows
            return {"items": rows}
        if path != "/v2/payouts":
            return next(p for p in self.payouts if path.endswith(p["id"]))
        start = int(params.get("startingAfter", 0))
        more = start + 1 < len(self.payouts)  # 한 건씩 나눠 준다
        return {"items": self.payouts[start:start + 1], "hasMore": more, "nextCursor": str(start + 1) if more else None}

    @staticmethod
    def _reply(data, status=200, encrypted=False):
        return httpx.Response(status, text=encrypt_jwe(data, KEY) if encrypted else json.dumps(data))


@contextmanager
def live(toss):
    with patch.multiple(
        settings, PG_MODE="production", TOSS_PAYOUTS_ENABLED=True, TOSS_SECRET_KEY="sk", TOSS_WEBHOOK_SECRET=KEY,
    ), patch("app.services.toss_payouts.httpx.request", toss.request):
        yield toss


def account_of(db, d) -> SellerPayoutAccount:
    db.expire_all()
    return db.query(SellerPayoutAccount).filter_by(user_id=d.seller.id).one()


@pytest.fixture
def settled(client, db, deal, admin_headers):
    """구매확정된 거래와 그 정산. 판매자는 아직 지급대행에 등록하지 않은 상태로 둔다."""
    d = deal(price=10_000).confirmed()
    sid = _settle(client, admin_headers, d)
    d.row.pg_provider = "tosspayments"  # 토스 live 키로 승인한 결제
    db.commit()
    account = account_of(db, d)
    account.provider_env = account.provider_seller_id = account.provider_status = None
    db.commit()

    def status():
        db.expire_all()
        return db.get(Settlement, sid)

    return d, sid, status


# ─── 암호화와 일정 ───────────────────────────────────────────────────────────

def test_jwe_matches_toss_format_and_rejects_tampering():
    token = encrypt_jwe({"이름": "김판매"}, KEY)
    header = json.loads(base64.urlsafe_b64decode(token.split(".")[0] + "=="))
    assert (header["alg"], header["enc"]) == ("dir", "A256GCM") and header["nonce"]
    assert datetime.fromisoformat(header["iat"]).utcoffset() == timedelta(hours=9) and "." not in header["iat"]
    assert token.split(".")[1] == ""  # dir 방식은 암호화된 키가 없다
    assert decrypt_jwe(token, KEY) == {"이름": "김판매"}
    for bad, key in ((token, "cd" * 32), (token[:-4] + "AAAA", KEY), ("a.b", KEY)):
        with pytest.raises(ValueError):
            decrypt_jwe(bad, key)


@pytest.mark.parametrize("utc,expected", [
    ("2027-01-06T01:00", {"scheduleType": "EXPRESS"}),  # 수요일 10:00
    ("2027-01-06T05:50", {"scheduleType": "SCHEDULED", "payoutDate": "2027-01-07"}),  # 14:50 마감
    ("2027-01-05T22:59", {"scheduleType": "SCHEDULED", "payoutDate": "2027-01-07"}),  # 수요일 07:59
    ("2027-01-08T07:00", {"scheduleType": "SCHEDULED", "payoutDate": "2027-01-11"}),  # 금요일 16:00 → 월요일
    ("2027-01-09T01:00", {"scheduleType": "SCHEDULED", "payoutDate": "2027-01-11"}),  # 토요일
])
def test_payout_schedule(utc, expected):
    assert payout_schedule(datetime.fromisoformat(utc).replace(tzinfo=timezone.utc)) == expected


@pytest.mark.parametrize("over", [
    {"TOSS_PAYOUTS_ENABLED": False}, {"TOSS_SECRET_KEY": None}, {"TOSS_WEBHOOK_SECRET": None},
    {"TOSS_WEBHOOK_SECRET": "not-a-security-key"}, {"PG_MODE": "other"},
])
def test_payouts_stay_closed_until_fully_configured(over):
    values = {
        "PG_MODE": "production", "TOSS_PAYOUTS_ENABLED": True, "TOSS_SECRET_KEY": "sk", "TOSS_WEBHOOK_SECRET": KEY,
    }
    with patch.multiple(settings, **{**values, **over}), pytest.raises(PayoutProviderError):
        get_payout_provider()


# ─── 판매자 등록 ─────────────────────────────────────────────────────────────

def test_saving_account_registers_then_updates_seller(client, db, deal):
    d = deal(registered=False)
    with live(FakeToss("APPROVAL_REQUIRED")) as toss:
        data = register_account(client, d.seller_h).json()["data"]
        assert (data["providerStatus"], data["providerError"]) == ("APPROVAL_REQUIRED", None)
        assert "seller_1" not in json.dumps(data)
        sent = toss.sellers["seller_1"]
        assert 7 <= len(sent["refSellerId"]) <= 20 and sent["businessType"] == "INDIVIDUAL"
        assert sent["individual"] == {"name": "김판매", "email": d.seller.email, "phone": "01012345678"}
        assert sent["account"] == {"bankCode": "88", "accountNumber": "110123456789", "holderName": "김판매"}

        # 유형이 같으면 고치고, 유형이 바뀌면 새로 등록한다
        register_account(client, d.seller_h, accountNumber="3333012345678")
        assert list(toss.sellers) == ["seller_1"] and "refSellerId" not in toss.calls[-1][2]
        assert toss.sellers["seller_1"]["account"]["accountNumber"] == "3333012345678"
        register_account(client, d.seller_h, **BUSINESS)
        assert account_of(db, d).provider_seller_id == "seller_2"
        company = toss.sellers["seller_2"]["company"]
        assert (company["name"], company["businessRegistrationNumber"]) == ("반월철강", "1208800767")


@pytest.mark.parametrize("fail", [
    (400, {"code": "NOT_MATCH_PAYEE_NAME", "message": "수취인 성명이 불일치 합니다."}), httpx.ConnectTimeout("t"), (500, {}),
])
def test_failed_registration_blocks_payout_until_it_succeeds(client, db, settled, admin_headers, fail):
    d, sid, status = settled
    with live(FakeToss()) as toss:
        toss.fail = fail
        data = register_account(client, d.seller_h).json()["data"]
        assert data["providerStatus"] is None and data["providerError"]
        toss.fail = fail
        res = _process(client, admin_headers, sid)  # 지급 전에 한 번 더 등록해 본다
        assert res.status_code == 409 and data["providerError"] in res.json()["detail"]
        assert status().status == "PENDING" and toss.payouts == []
        assert _process(client, admin_headers, sid).json()["data"]["status"] == "PAYING"
        assert account_of(db, d).provider_error is None


def test_unverified_seller_waits_for_webhook(client, db, settled, admin_headers):
    d, sid, status = settled
    with live(FakeToss("APPROVAL_REQUIRED")) as toss:
        res = _process(client, admin_headers, sid)
        assert res.status_code == 409 and "본인인증" in res.json()["detail"] and toss.payouts == []

    def event(seller_status, seller_id="seller_1"):
        return _webhook(client, {"eventType": "seller.changed", "entityBody": {"id": seller_id, "status": seller_status}})

    def notices():
        return [n.title for n in db.query(Notification).filter_by(user_id=d.seller.id, reference_type="settlement")]

    for args in (("PARTIALLY_APPROVED", "other"), ("UNKNOWN",)):
        assert event(*args).status_code == 200
        assert account_of(db, d).provider_status == "APPROVAL_REQUIRED"
    assert _webhook(client, {"eventType": "seller.changed", "entityBody": {}}).status_code == 400
    event("PARTIALLY_APPROVED"), event("PARTIALLY_APPROVED"), event("APPROVED")
    assert account_of(db, d).provider_status == "APPROVED"
    assert notices() == ["정산 계좌 확인이 끝났어요"]  # 중복 이벤트와 전체 승인 전환은 다시 알리지 않는다
    event("KYC_REQUIRED")
    assert notices()[-1] == "고객확인이 필요해요"
    with live(FakeToss("KYC_REQUIRED")):
        assert "고객확인" in _process(client, admin_headers, sid).json()["detail"]
    assert status().status == "PENDING"


def test_seller_event_is_ignored_while_new_account_is_unsent(client, db, settled):
    """바꾼 계좌를 아직 보내지 못했는데 승인 이벤트가 오면, 예전 계좌로 지급하게 될 수 있다."""
    d, _, _ = settled
    account = account_of(db, d)
    account.provider_seller_id = "seller_1"
    db.commit()
    _webhook(client, {"eventType": "seller.changed", "entityBody": {"id": "seller_1", "status": "APPROVED"}})
    assert account_of(db, d).provider_status is None


# ─── 지급 ────────────────────────────────────────────────────────────────────

def test_payout_request_then_completed_webhook(client, settled, admin_headers):
    d, sid, status = settled
    with live(FakeToss()) as toss:
        assert _process(client, admin_headers, sid).json()["data"]["status"] == "PAYING"
        assert _process(client, admin_headers, sid).status_code == 409
        [sent] = toss.payouts
        _, _, _, headers = toss.calls[-1]
    assert sent["destination"] == "seller_1" and sent["amount"] == {"currency": "KRW", "value": 9_650}
    assert len(sent["transactionDescription"]) <= 7
    assert headers["Idempotency-Key"] == sent["refPayoutId"] == status().payout_ref
    assert status().payout_id == "FPA_1"
    _webhook(client, {"eventType": "payout.changed", "entityBody": {**sent, "status": "COMPLETED"}})
    assert status().status == "COMPLETED" and d.row.status == "SETTLED"


def test_account_is_locked_while_paying(client, db, settled, admin_headers):
    d, sid, status = settled
    with live(FakeToss()) as toss:
        _process(client, admin_headers, sid)
        res = register_account(client, d.seller_h, accountNumber="3333012345678")
        assert res.status_code == 409 and "지급 중" in res.json()["detail"]
        assert toss.sellers["seller_1"]["account"]["accountNumber"] == "110123456789"
        assert account_of(db, d).account_last4 == "6789"
        _webhook(client, {"eventType": "payout.changed", "entityBody": {**toss.payouts[0], "status": "FAILED"}})
        assert status().status == "FAILED"
        assert register_account(client, d.seller_h, accountNumber="3333012345678").status_code == 200


def test_seller_from_trial_keys_is_registered_again_with_live_keys(client, db, settled, admin_headers):
    d, sid, _ = settled
    account = account_of(db, d)
    account.provider_env, account.provider_seller_id, account.provider_status = "tosspayments-test", "seller_t", "APPROVED"
    db.commit()
    with live(FakeToss()) as toss:
        assert _process(client, admin_headers, sid).json()["data"]["status"] == "PAYING"
    assert "seller_t" not in toss.sellers and toss.payouts[0]["destination"] == "seller_1"
    account = account_of(db, d)
    assert (account.provider_env, account.provider_seller_id) == ("tosspayments", "seller_1")


@pytest.mark.parametrize("approved_in", ["sandbox", "tosspayments-test"])
def test_trial_payment_is_never_paid_out_with_real_money(client, db, deal, settled, admin_headers, approved_in):
    d, sid, status = settled
    d.row.pg_provider = approved_in
    db.commit()
    unsettled = deal(price=20_000).confirmed()  # 샌드박스에서 승인되어 아직 정산에 묶이지 않았다
    with live(FakeToss()) as toss:
        res = _process(client, admin_headers, sid)
        assert res.status_code == 409 and approved_in in res.json()["detail"]
        assert client.post(f"{ADMIN}/settlements/aggregate", headers=admin_headers).json()["data"]["items"] == []
        assert toss.payouts == []
    assert status().status == "PENDING" and unsettled.row.settlement_id is None


def test_real_payment_is_not_closed_by_the_sandbox(client, db, deal, settled, admin_headers):
    """결제를 급히 끄려고 PG_MODE를 sandbox로 되돌리면, 돈은 그대로인데 지급·환불한 것으로 적힐 수 있다."""
    _, sid, status = settled
    disputed = deal().delivered()
    disputed.dispute()
    disputed.row.pg_provider = "tosspayments"
    db.commit()
    assert _process(client, admin_headers, sid).status_code == 409
    res = client.post(f"{ADMIN}/payments/{disputed.id}/resolve-dispute", headers=admin_headers, json={"resolution": "REFUNDED"})
    assert res.status_code == 409 and "PG_MODE" in res.json()["detail"]
    assert (status().status, disputed.row.status) == ("PENDING", "DISPUTED")
    # 실제로 요청해 둔 지급을 샌드박스가 끝난 것으로 답하면 안 된다
    row = status()
    row.status, row.payout_id = "PAYING", "FPA_1"
    row.payout_requested_at = datetime.now(timezone.utc) - timedelta(hours=1)
    db.commit()
    assert _sync(client, admin_headers, sid).status_code == 409
    assert svc.sync_paying_settlements(db) == [] and status().status == "PAYING"


def test_rejected_payout_can_be_retried(client, settled, admin_headers):
    d, sid, status = settled
    with live(FakeToss()) as toss:
        register_account(client, d.seller_h)
        toss.fail = (400, {"code": "NOT_ALLOWED_HOLIDAY", "message": "공휴일은 지급일로 선택할 수 없습니다."})
        data = _process(client, admin_headers, sid).json()["data"]
        assert (data["status"], data["payoutFailureReason"]) == ("FAILED", "공휴일은 지급일로 선택할 수 없습니다.")
        assert _process(client, admin_headers, sid).json()["data"]["status"] == "PAYING"
        assert len(toss.payouts) == 1


def _sync(client, headers, sid):
    return client.post(f"{ADMIN}/settlements/{sid}/sync", headers=headers)


@pytest.mark.parametrize("final,expected,reason", [
    ({"status": "COMPLETED"}, "COMPLETED", None),
    ({"status": "FAILED", "error": {"code": "X", "message": "해지 계좌"}}, "FAILED", "해지 계좌"),
    ({"status": "APPROVAL_EXPIRED"}, "FAILED", "토스 상점관리자에서 기한 안에 승인하지 않았습니다"),
    ({"status": "APPROVAL_PENDING"}, "PAYING", None),
])
def test_sync_reads_result_by_id(client, settled, admin_headers, final, expected, reason):
    _, sid, status = settled
    with live(FakeToss()) as toss:
        _process(client, admin_headers, sid)
        toss.payouts[0].update(final)
        data = _sync(client, admin_headers, sid).json()["data"]
        assert (data["status"], data["payoutFailureReason"]) == (expected, reason)
        assert toss.calls[-1][1] == "/v2/payouts/FPA_1"


def test_lost_response_is_found_by_our_reference(client, settled, admin_headers):
    """응답을 못 받은 지급은 다시 보내지 않고, 목록을 끝까지 뒤져 결과를 찾는다."""
    _, sid, status = settled
    with live(FakeToss()) as toss:
        register_account(client, settled[0].seller_h)
        toss.payouts = [{"id": f"OLD_{i}", "refPayoutId": f"old-{i}", "status": "COMPLETED"} for i in range(2)]
        toss.lose_response = True
        assert _process(client, admin_headers, sid).json()["data"]["status"] == "PAYING"
        assert status().payout_id is None and _process(client, admin_headers, sid).status_code == 409
        assert _sync(client, admin_headers, sid).json()["data"]["status"] == "PAYING"
        assert status().payout_id == "FPA_3" and len(toss.payouts) == 3


def test_unreceived_request_fails_only_after_waiting(client, db, settled, admin_headers):
    _, sid, status = settled
    with live(FakeToss()) as toss:
        register_account(client, settled[0].seller_h)
        toss.fail = httpx.ConnectTimeout("t")
        assert _process(client, admin_headers, sid).json()["data"]["status"] == "PAYING"
        assert _sync(client, admin_headers, sid).json()["data"]["status"] == "PAYING"  # 방금 보낸 요청
        toss.fail = (404, {"message": "없음"})  # 조회 오류는 지급 실패가 아니다
        assert _sync(client, admin_headers, sid).status_code == 502
        status().payout_requested_at = datetime.now(timezone.utc) - svc.PAYOUT_NOT_FOUND_AFTER
        db.commit()
        data = _sync(client, admin_headers, sid).json()["data"]
        assert data["status"] == "FAILED" and "상점관리자" in data["payoutFailureReason"]


def test_background_job_applies_payout_results(client, db, settled, admin_headers):
    _, sid, status = settled
    with live(FakeToss()) as toss, patch.object(auto_confirm, "SessionLocal", return_value=db), \
            patch.object(db, "close"):
        _process(client, admin_headers, sid)
        toss.fail = httpx.ConnectTimeout("t")
        auto_confirm.run_once()  # 조회에 실패해도 다음 주기에 다시 한다
        assert status().status == "PAYING"
        toss.payouts[0]["status"] = "COMPLETED"
        auto_confirm.run_once()
        assert status().status == "COMPLETED"


def test_sync_permissions_and_missing(client, settled, admin_headers):
    d, sid, _ = settled
    assert _sync(client, d.seller_h, sid).status_code == 403
    assert _sync(client, admin_headers, 999_999).status_code == 404
    assert _sync(client, admin_headers, sid).json()["data"]["status"] == "PENDING"


@pytest.mark.parametrize("response", [
    httpx.Response(200, text="not a jwe"), httpx.Response(200, text="{}"), httpx.Response(503, text="<html>"),
    httpx.Response(409, text='{"error": {"message": "처리 중"}}'),
])
def test_unreadable_answers_are_unknown_not_failed(client, settled, admin_headers, response):
    d, sid, status = settled
    with live(FakeToss()) as toss:
        register_account(client, d.seller_h)
        with patch("app.services.toss_payouts.httpx.request", return_value=response):
            assert _process(client, admin_headers, sid).json()["data"]["status"] == "PAYING"
        provider = get_payout_provider()
        with patch.object(toss, "_handle", return_value={"items": []}), pytest.raises(PayoutResultUnknown), \
                patch("app.services.toss_payouts.httpx.request", toss.request):
            provider.request(svc.PayoutRequest(ref="r", seller_id="s", amount=1))


# ─── 국세청 상태조회 ─────────────────────────────────────────────────────────

def _nts(code, number="1208800767"):
    return httpx.Response(200, json={"status_code": "OK", "data": [{"b_no": number, "b_stt_cd": code}]},
                          request=httpx.Request("POST", business_registry.STATUS_URL))


@pytest.mark.parametrize("answer,status,detail", [
    (_nts("01"), 200, None), (_nts("02"), 400, "휴업"), (_nts("03"), 400, "폐업"), (_nts(""), 400, "등록되지 않은"),
    (_nts("01", number="0000000000"), 503, "국세청"), (httpx.ConnectTimeout("t"), 503, "국세청"),
    (httpx.Response(401, text="SERVICE_KEY", request=httpx.Request("POST", "https://x/?serviceKey=nts-key")), 503, "국세청"),
])
def test_business_number_is_checked_with_tax_office(client, deal, caplog, answer, status, detail):
    d = deal(registered=False)
    with patch.object(settings, "NTS_API_KEY", "nts-key"), \
            patch.object(business_registry.httpx, "post", side_effect=[answer, answer]) as post:
        saved = register_account(client, d.seller_h, **BUSINESS)
        badge = client.post(
            "/api/v1/users/me/verify-business", headers=d.seller_h, json={"businessNumber": "120-88-00767"},
        )
    assert post.call_args.kwargs["json"] == {"b_no": ["1208800767"]}
    for res in (saved, badge):
        assert res.status_code == status and (detail is None or detail in res.json()["detail"])
    assert "nts-key" not in caplog.text
    stored = client.get(f"{PAY}/payout-account", headers=d.seller_h).json()["data"]
    assert (stored is not None) == (status == 200)
