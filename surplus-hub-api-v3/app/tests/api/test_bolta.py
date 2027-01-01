"""볼타 세금계산서 연동: 발행 요청, 결과 조회, 웹훅, 실제 결제와 테스트 결제의 구분."""

import base64
import hashlib
import hmac
import json
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import httpx
import pytest

from app.core.config import settings
from app.models.payment import SellerPayoutAccount, Settlement, TaxInvoice
from app.services import auto_confirm
from app.services import tax_invoice_service as tax
from app.services.tax_invoice_provider import TaxInvoiceProviderError, get_tax_invoice_provider
from app.tests.api.test_payments import (  # noqa: F401  (fixture 재사용)
    ADMIN, BUSINESS, PAY, _clean_tables, _issue, _process, _settle, deal, register_account,
)

WEBHOOK_KEY = b"0123456789abcdef0123456789abcdef"
WEBHOOK_SECRET = "whsec_" + base64.b64encode(WEBHOOK_KEY).decode()
NUMBER = "202612314100012300000001"
BOLTA = {
    "TAX_INVOICE_PROVIDER": "bolta", "BOLTA_API_KEY": "test_key", "BOLTA_WEBHOOK_SECRET": WEBHOOK_SECRET,
    "PLATFORM_BUSINESS_NUMBER": "2208162517", "PLATFORM_COMPANY_NAME": "자투리", "PLATFORM_REPRESENTATIVE": "김대표",
    "PLATFORM_ADDRESS": "서울", "PLATFORM_INVOICE_EMAIL": "tax@example.com",
}


class FakeBolta:
    def __init__(self):
        self.requests: dict[str, dict] = {}  # 우리 요청 번호 → 본문
        self.done: dict[str, str] = {}  # issuanceKey → 승인번호
        self.fail = None  # (HTTP 상태, 본문) 또는 예외. 한 번만 쓴다
        self.lose_response = False

    def request(self, method, url, *, auth, timeout, headers=None, json=None, params=None):
        assert auth == ("test_key", "") and url.startswith("https://xapi.bolta.io/v1/taxInvoices/")
        path = url.removeprefix("https://xapi.bolta.io/v1/taxInvoices/")
        if self.fail:
            fail, self.fail = self.fail, None
            if isinstance(fail, Exception):
                raise fail
            return httpx.Response(fail[0], json=fail[1])
        if method == "POST":
            assert path == "issue"
            ref = headers["Bolta-Client-Reference-Id"]
            assert ref not in self.requests  # 같은 번호로 다시 보내지 않는다
            self.requests[ref] = json
            if self.lose_response:
                self.lose_response = False
                raise httpx.ReadTimeout("t")
            return httpx.Response(200, json={"issuanceKey": f"key-{ref}"})
        if path == "issue/status":
            ref = params["clientReferenceId"]
            if ref not in self.requests:
                return httpx.Response(400, json={"code": "INVALID_REQUEST", "message": "요청 없음"})
            return httpx.Response(200, json={"issuanceKey": f"key-{ref}", "clientReferenceId": ref, "message": "처리 중"})
        if path in self.done:
            return httpx.Response(200, json={"issuanceKey": path, "ntsTransactionId": self.done[path]})
        return httpx.Response(400, json={"code": "TAX_INVOICE_RETRIEVE_NOT_AVAILABLE", "message": "발행 전"})

    def finish(self):
        [ref] = list(self.requests)[-1:]
        self.done[f"key-{ref}"] = NUMBER
        return f"key-{ref}"


@contextmanager
def live(bolta, **over):
    with patch.multiple(settings, **{**BOLTA, **over}), patch("app.services.bolta.httpx.request", bolta.request):
        yield bolta


@pytest.fixture
def paid(client, db, deal, admin_headers):
    """사업자 판매자에게 지급까지 끝난 정산."""
    d = deal(price=100_000).confirmed()
    sid = _settle(client, admin_headers, d)
    register_account(client, d.seller_h, **BUSINESS)
    assert _process(client, admin_headers, sid).json()["data"]["status"] == "COMPLETED"
    db.get(Settlement, sid).processed_at = datetime(2026, 12, 30, 15, 30, tzinfo=timezone.utc)  # 한국 시각 12월 31일
    db.commit()
    return d, sid


def issue(client, headers, sid):
    return _issue(client, headers, issuerType="PLATFORM_COMMISSION", settlementId=sid)


def sync(client, headers, invoice_id):
    return client.post(f"{ADMIN}/tax-invoices/{invoice_id}/sync", headers=headers)


def webhook(client, payload, *, at=None, secret=WEBHOOK_KEY, prefix="", configured=WEBHOOK_SECRET):
    raw, stamp = json.dumps(payload, indent=1).encode(), str(int(at or time.time()))
    digest = hmac.new(secret, f"evt_1.{stamp}.".encode() + raw, hashlib.sha256).digest()
    with patch.object(settings, "BOLTA_WEBHOOK_SECRET", configured):
        return client.post(f"{PAY}/webhook/bolta", content=raw, headers={
            "webhook-id": "evt_1", "webhook-timestamp": stamp,
            "webhook-signature": prefix + "v1," + base64.b64encode(digest).decode(),
        })


def success(key):
    return {"eventType": "TAX_INVOICE_ISSUANCE_SUCCESS", "data": {"issuanceKey": key, "taxInvoiceUrl": "https://x"}}


def failure(key):
    cause = {"code": "INVALID_SUPPLIED_BUSINESS", "message": "폐업한 사업자입니다."}
    return {"eventType": "TAX_INVOICE_ISSUANCE_FAILURE", "data": {"issuanceKey": key, "cause": cause}}


# ─── 발행 ────────────────────────────────────────────────────────────────────

def test_issue_then_success_webhook(client, db, paid, admin_headers):
    d, sid = paid
    with live(FakeBolta()) as bolta:
        data = issue(client, admin_headers, sid).json()["data"]
        assert (data["status"], data["ntsConfirmNum"], data["provider"]) == ("ISSUING", None, "bolta")
        assert data["supplyDate"] == "2026-12-31"
        assert issue(client, admin_headers, sid).status_code == 409  # 발행 중에는 다시 요청하지 않는다
        [body] = bolta.requests.values()
        assert (body["date"], body["purpose"], body["taxType"]) == ("2026-12-31", "RECEIPT", "TAXABLE")
        assert body["supplier"]["identificationNumber"] == "2208162517"
        assert body["supplied"] == {
            "identificationNumber": "1208800767", "organizationName": "반월철강", "representativeName": "김판매",
            "address": "경기 안산시 단원구 1", "managers": [{"email": d.seller.email}],
        }
        [item] = body["items"]
        assert (item["supplyCost"], item["tax"]) == (3_182, 318) and item["date"] == body["date"]

        assert webhook(client, success(bolta.finish())).json()["data"] == {"invoiceStatus": "ISSUED"}
        assert webhook(client, failure(bolta.finish())).json()["data"] == {"invoiceStatus": "ISSUED"}  # 늦게 온 이벤트
    detail = client.get(f"{ADMIN}/settlements/{sid}", headers=admin_headers).json()["data"]
    assert (detail["platformInvoiceStatus"], detail["platformInvoiceNum"]) == ("ISSUED", NUMBER)


def test_failure_webhook_allows_new_request(client, paid, admin_headers):
    _, sid = paid
    with live(FakeBolta()) as bolta:
        first = issue(client, admin_headers, sid).json()["data"]
        [ref] = bolta.requests
        webhook(client, failure(f"key-{ref}"))
        listed = client.get(f"{ADMIN}/tax-invoices", headers=admin_headers).json()["data"]["items"]
        assert (listed[0]["id"], listed[0]["status"]) == (first["id"], "FAILED")
        assert listed[0]["providerMessage"] == "폐업한 사업자입니다. (INVALID_SUPPLIED_BUSINESS)"
        assert issue(client, admin_headers, sid).json()["data"]["status"] == "ISSUING"
        assert len(bolta.requests) == 2


@pytest.mark.parametrize("fail,status,message", [
    ((400, {"code": "INVALID_REQUEST", "message": "발행 기한이 지났습니다."}), "FAILED", "발행 기한이 지났습니다."),
    ((401, {}), "FAILED", "볼타가 발행 요청을 거절했습니다 (401)"),
    ((500, {}), "ISSUING", None), ((200, {}), "ISSUING", None), ((200, []), "ISSUING", None),
    (httpx.ConnectTimeout("t"), "ISSUING", None),
])
def test_rejected_and_unknown_requests(client, paid, admin_headers, fail, status, message):
    _, sid = paid
    with live(FakeBolta()) as bolta:
        bolta.fail = fail
        data = issue(client, admin_headers, sid).json()["data"]
    assert (data["status"], data["providerMessage"]) == (status, message)


def test_lost_response_is_resolved_by_reference(client, db, paid, admin_headers):
    """응답을 못 받으면 issuanceKey를 모른다. 이벤트가 오면 우리 요청 번호로 키를 찾아 맞춘다."""
    _, sid = paid
    with live(FakeBolta()) as bolta:
        bolta.lose_response = True
        invoice_id = issue(client, admin_headers, sid).json()["data"]["id"]
        assert db.get(TaxInvoice, invoice_id).provider_key is None
        [ref] = bolta.requests
        assert webhook(client, failure(f"key-{ref}")).json()["data"] == {"invoiceStatus": "FAILED"}
        assert webhook(client, failure("key-other")).json()["data"] == {"invoiceStatus": None}


def test_sync_and_missing_requests(client, db, paid, admin_headers, moderator_headers):
    _, sid = paid
    with live(FakeBolta()) as bolta:
        bolta.fail = httpx.ConnectTimeout("t")  # 볼타에 닿지 못한 요청
        invoice_id = issue(client, admin_headers, sid).json()["data"]["id"]
        assert sync(client, moderator_headers, invoice_id).status_code == 403
        assert sync(client, admin_headers, 999_999).status_code == 404
        assert sync(client, admin_headers, invoice_id).json()["data"]["status"] == "ISSUING"
        for fail in ((500, {}), (400, {"code": "OTHER"}), httpx.ReadTimeout("t")):
            bolta.fail = fail
            assert sync(client, admin_headers, invoice_id).status_code == 502
        db.expire_all()
        db.get(TaxInvoice, invoice_id).issued_at = datetime.now(timezone.utc) - tax.NOT_FOUND_AFTER
        db.commit()
        data = sync(client, admin_headers, invoice_id).json()["data"]
        assert data["status"] == "FAILED" and "접수되지 않은" in data["providerMessage"]

        second = issue(client, admin_headers, sid).json()["data"]["id"]
        pending = sync(client, admin_headers, second).json()["data"]
        assert (pending["status"], pending["providerMessage"]) == ("ISSUING", "처리 중")
        bolta.finish()
        assert sync(client, admin_headers, second).json()["data"]["ntsConfirmNum"] == NUMBER
        assert sync(client, admin_headers, second).json()["data"]["status"] == "ISSUED"


def test_background_job_finishes_invoices(client, db, paid, admin_headers):
    _, sid = paid
    with live(FakeBolta()) as bolta, patch.object(auto_confirm, "SessionLocal", return_value=db), \
            patch.object(db, "close"):
        invoice_id = issue(client, admin_headers, sid).json()["data"]["id"]
        bolta.finish()
        bolta.fail = httpx.ReadTimeout("t")
        auto_confirm.run_once()  # 조회에 실패해도 다음 주기에 다시 한다
        db.expire_all()
        assert db.get(TaxInvoice, invoice_id).status == "ISSUING"
        auto_confirm.run_once()
        db.expire_all()
        assert db.get(TaxInvoice, invoice_id).nts_confirm_num == NUMBER


def test_who_can_receive_an_invoice(client, db, paid, admin_headers):
    d, sid = paid
    with live(FakeBolta()) as bolta:
        direct = _issue(client, admin_headers, issuerType="SELLER_DIRECT", paymentId=d.id).json()["data"]
        assert direct["status"] == "FAILED" and "인증서" in direct["providerMessage"]
        account = db.query(SellerPayoutAccount).filter_by(user_id=d.seller.id).one()
        account.business_address = "가" * 151  # 볼타 한도를 넘는 주소는 빼고 보낸다
        db.commit()
        assert issue(client, admin_headers, sid).status_code == 200
        assert [body["supplied"]["address"] for body in bolta.requests.values()] == [None]


# ─── 웹훅 서명 ───────────────────────────────────────────────────────────────

def test_webhook_signature(client):
    event = success("key-none")
    assert webhook(client, event).status_code == 200
    assert webhook(client, event, prefix="v1,b2xk ").status_code == 200  # 키 교체 중에는 서명이 여러 개다
    assert webhook(client, event, secret=b"wrong").status_code == 401
    for shift in (-400, 400):
        assert webhook(client, event, at=time.time() + shift).status_code == 401
    assert webhook(client, event, configured="whsec_not base64").status_code == 401
    assert webhook(client, event, configured=None).status_code == 503
    assert webhook(client, {"eventType": "CASH_RECEIPT_ISSUED"}).status_code == 200
    for bad in ([], {"eventType": "TAX_INVOICE_ISSUANCE_SUCCESS"}):
        assert webhook(client, bad).status_code == 400
    with patch.object(settings, "BOLTA_WEBHOOK_SECRET", WEBHOOK_SECRET):
        headers = {"webhook-id": "e", "webhook-timestamp": "abc", "webhook-signature": "v1,x"}
        assert client.post(f"{PAY}/webhook/bolta", content=b"{}", headers=headers).status_code == 401
        assert client.post(f"{PAY}/webhook/bolta", content=b"{}").status_code == 401


# ─── 실제 결제와 테스트 결제 ─────────────────────────────────────────────────

@pytest.mark.parametrize("over,name", [
    ({"PG_MODE": "sandbox", "TAX_INVOICE_PROVIDER": "sandbox"}, "sandbox"),
    ({"PG_MODE": "production", "TOSS_SECRET_KEY": "test_sk_1", "TAX_INVOICE_PROVIDER": "sandbox"}, "sandbox"),
    ({"PG_MODE": "production", "TOSS_SECRET_KEY": "live_sk_1", "TAX_INVOICE_PROVIDER": "sandbox"}, None),
    ({"PG_MODE": "production", "TOSS_SECRET_KEY": None, "TAX_INVOICE_PROVIDER": "sandbox"}, None),
    ({"PG_MODE": "sandbox"}, "bolta"), ({"PG_MODE": "production", "TOSS_SECRET_KEY": "test_sk_1"}, "bolta"),
    ({"PG_MODE": "production", "TOSS_SECRET_KEY": "live_sk_1"}, None),
    ({"PG_MODE": "production", "TOSS_SECRET_KEY": "live_sk_1", "BOLTA_API_KEY": "live_key"}, "bolta"),
    ({"PG_MODE": "sandbox", "BOLTA_API_KEY": "live_key"}, None),
    ({"PLATFORM_BUSINESS_NUMBER": "220-81-62517"}, None), ({"PLATFORM_INVOICE_EMAIL": None}, None),
    ({"BOLTA_API_KEY": None}, None), ({"TAX_INVOICE_PROVIDER": "popbill"}, None),
])
def test_fake_invoices_never_mix_with_real_payments(over, name):
    with patch.multiple(settings, **{**BOLTA, **over}):
        if name:
            assert get_tax_invoice_provider().name == name
        else:
            with pytest.raises(TaxInvoiceProviderError):
                get_tax_invoice_provider()


def test_unconfigured_provider_leaves_no_record(client, db, paid, admin_headers):
    _, sid = paid
    with patch.multiple(settings, **{**BOLTA, "BOLTA_API_KEY": None}):
        assert issue(client, admin_headers, sid).status_code == 503
    assert db.query(TaxInvoice).count() == 0
    with live(FakeBolta()):
        invoice_id = issue(client, admin_headers, sid).json()["data"]["id"]
    assert sync(client, admin_headers, invoice_id).status_code == 502  # 발행 뒤 공급자 설정을 바꾼 경우


def test_trial_settlement_is_never_invoiced_for_real(client, db, paid, admin_headers):
    d, sid = paid
    d.row.pg_provider = "tosspayments-test"
    db.commit()
    with live(FakeBolta()) as bolta:
        res = issue(client, admin_headers, sid)
    assert res.status_code == 409 and "tosspayments-test" in res.json()["detail"]
    assert bolta.requests == {} and db.query(TaxInvoice).count() == 0
