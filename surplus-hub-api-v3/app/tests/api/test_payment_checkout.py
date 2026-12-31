"""구매자 결제 화면이 쓰는 흐름: 가상계좌, 환불 계좌, 거래 연동, 자동 구매확정, 정산 계좌, 지급 상태."""

import asyncio
import base64
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from app.core import crypto
from app.core.config import settings
from app.models.notification import Notification
from app.models.payment import Payment, SellerPayoutAccount, Settlement
from app.models.transaction import Transaction
from app.models.user import User
from app.services import auto_confirm
from app.services import payment_service as svc
from app.services.payout_provider import PayoutProviderError, PayoutResult
from app.services.pg_provider import (
    PGApproval, PGProviderError, RefundAccount, TossPaymentsProvider, VirtualAccount, parse_approval, pg_provider,
)
from app.tests.api.test_payments import (  # noqa: F401  (fixture 재사용)
    ADMIN, PAY, Deal, _clean_tables, _process, _Response, _settle, _webhook, deal, register_account,
)

VBANK = "sandbox-vbank-1"


def waiting(d: Deal) -> Deal:
    assert d.prepare().status_code == 200
    d.key = VBANK
    res = d.confirm()
    assert res.status_code == 200 and res.json()["data"]["status"] == "WAITING_DEPOSIT"
    return d


def deposited(d: Deal) -> Deal:
    waiting(d)
    assert d.client.post(f"{PAY}/{d.id}/sandbox-deposit", headers=d.buyer_h).json()["data"]["status"] == "ESCROW_HELD"
    return d


def refund_account(d: Deal, headers=None, **over):
    return d.client.put(f"{PAY}/{d.id}/refund-account", headers=headers or d.buyer_h, json={
        "bankCode": "88", "accountNumber": "110-123-456789", "holderName": "김구매", **over,
    })


def tx_of(d: Deal) -> Transaction:
    d.db.expire_all()
    return d.db.get(Transaction, d.tx_id)


def notified(d: Deal, user: User) -> list[str]:
    return [n.title for n in d.db.query(Notification).filter_by(
        user_id=user.id, reference_type="payment", reference_id=d.id,
    ).order_by(Notification.id)]


# ─── 결제 설정 ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("env,mode,keys,enabled", [
    ("test", "sandbox", {}, True),
    ("prod", "sandbox", {}, False),
    ("prod", "sandbox", {"ALLOW_SANDBOX_PAYMENTS": True}, True),
    ("prod", "production", {"TOSS_SECRET_KEY": "sk"}, False),  # 결제창을 열 키가 없다
    ("prod", "production", {"TOSS_SECRET_KEY": "sk", "TOSS_CLIENT_KEY": "ck", "TOSS_WEBHOOK_SECRET": "wh"}, True),
    # 웹훅 비밀 키가 없으면 가상계좌 입금을 알 수 없다
    ("prod", "production", {"TOSS_SECRET_KEY": "sk", "TOSS_CLIENT_KEY": "ck"}, False),
])
def test_config_tells_client_whether_to_show_checkout(client, env, mode, keys, enabled):
    values = {
        "ALLOW_SANDBOX_PAYMENTS": False, "TOSS_SECRET_KEY": None, "TOSS_CLIENT_KEY": None, "TOSS_WEBHOOK_SECRET": None,
        **keys, "APP_ENV": env, "PG_MODE": mode,
    }
    with patch.multiple(settings, **values):
        data = client.get(f"{PAY}/config").json()["data"]
    assert (data["enabled"], data["mode"]) == (enabled, mode)
    assert data["clientKey"] == ("ck" if enabled and mode == "production" else None)
    assert data["methods"] == ["TRANSFER", "VIRTUAL_ACCOUNT"]
    assert "sk" not in data.values()


@pytest.mark.parametrize("limits,opens", [
    ({"PAYMENT_SELLER_IDS": ["seller"]}, True), ({"PAYMENT_SELLER_IDS": [0]}, False),
    ({"PAYMENT_MAX_AMOUNT": 10_000}, True), ({"PAYMENT_MAX_AMOUNT": 9_999}, False),
    ({"PAYMENT_SELLER_IDS": ["seller"], "PAYMENT_MAX_AMOUNT": 9_999}, False),
])
def test_pilot_opens_payment_only_for_chosen_deals(client, deal, limits, opens):
    d = deal(price=10_000)
    if "PAYMENT_SELLER_IDS" in limits:
        limits = {**limits, "PAYMENT_SELLER_IDS": [d.seller.id if i == "seller" else i for i in limits["PAYMENT_SELLER_IDS"]]}
    with patch.multiple(settings, **limits):
        assert client.get(f"{PAY}/config").json()["data"]["limited"] is True
        tx = client.get(f"/api/v1/transactions/{d.tx_id}", headers=d.buyer_h).json()["data"]
        assert tx["paymentAvailable"] is opens
        res = d.prepare()
    assert res.status_code == (200 if opens else 409)
    assert opens or "아직 안전결제" in res.json()["detail"]


def test_prepare_is_closed_until_every_toss_key_is_set(deal):
    keys = {"TOSS_SECRET_KEY": "sk", "TOSS_CLIENT_KEY": "ck", "TOSS_WEBHOOK_SECRET": None}
    with patch.multiple(settings, PG_MODE="production", **keys):
        assert deal().prepare().status_code == 409


def test_closing_the_pilot_keeps_paid_deals_moving(client, deal):
    d = deal().held()
    with patch.object(settings, "PAYMENT_SELLER_IDS", [0]):
        assert d.deliver().status_code == 200 and d.purchase().status_code == 200


# ─── 결제 준비·재개 ──────────────────────────────────────────────────────────

def test_prepare_requires_seller_confirmation(deal):
    assert deal(status="PENDING").prepare().status_code == 409


def test_prepare_resumes_unpaid_order(deal, db):
    """결제창을 닫고 다시 눌러도 막히지 않고 같은 주문으로 이어진다."""
    d = deal()
    first = d.prepare().json()["data"]
    assert d.prepare().json()["data"] == first
    assert db.query(Payment).filter_by(transaction_id=d.tx_id).count() == 1
    assert d.confirm().status_code == 200
    assert d.prepare().status_code == 409


@pytest.mark.parametrize("status", ["CANCELLED", "COMPLETED"])
def test_confirm_refused_when_transaction_ended_meanwhile(deal, db, status):
    d = deal()
    d.prepare()
    tx_of(d).status = status
    db.commit()
    with patch.object(pg_provider, "confirm") as call:
        assert d.confirm().status_code == 409
    call.assert_not_called()  # 승인하지 않았으므로 돈도 빠져나가지 않는다


# ─── 가상계좌 ────────────────────────────────────────────────────────────────

def test_virtual_account_waits_then_holds(client, deal):
    d = waiting(deal())
    data = client.get(f"{PAY}/{d.id}", headers=d.buyer_h).json()["data"]
    assert data["method"] == "VIRTUAL_ACCOUNT" and data["paidAt"] is None
    assert data["virtualAccount"]["bankName"] == "우리은행" and data["virtualAccount"]["dueAt"]
    # 입금할 계좌는 구매자에게만 보인다
    assert client.get(f"{PAY}/{d.id}", headers=d.seller_h).json()["data"]["virtualAccount"] is None

    assert d.confirm().status_code == 200  # 같은 키 재시도
    assert d.deliver().status_code == 409  # 입금 전에는 전달할 수 없다
    assert client.post(f"{PAY}/{d.id}/sandbox-deposit", headers=d.seller_h).status_code == 403
    assert client.post(f"{PAY}/{d.id}/sandbox-deposit", headers=d.buyer_h).json()["data"]["status"] == "ESCROW_HELD"
    assert d.row.paid_at
    assert client.post(f"{PAY}/{d.id}/sandbox-deposit", headers=d.buyer_h).status_code == 409


def test_sandbox_deposit_does_not_exist_in_production(client, deal):
    d = waiting(deal())
    with patch.object(settings, "PG_MODE", "production"):
        assert client.post(f"{PAY}/{d.id}/sandbox-deposit", headers=d.buyer_h).status_code == 404
    assert d.row.status == "WAITING_DEPOSIT"


def _deposit_callback(d, remote_status, body_status="DONE"):
    """DEPOSIT_CALLBACK 본문에는 paymentKey도 금액도 없다. 저장해 둔 키로 단건 조회한다."""
    remote = {"orderId": d.order_id, "status": remote_status, "totalAmount": d.price, "method": "가상계좌"}
    with patch.object(settings, "PG_MODE", "production"), \
            patch.object(pg_provider, "get_payment", return_value=remote) as call:
        res = _webhook(d.client, {
            "createdAt": "2026-12-31T10:00:00", "secret": "ps_x", "status": body_status,
            "transactionKey": "tk", "orderId": d.order_id,
        })
    call.assert_called_once_with(payment_key=VBANK)
    return res


def test_deposit_callback_moves_to_escrow_and_back(deal):
    d = waiting(deal())
    assert _deposit_callback(d, "DONE").status_code == 200
    assert d.row.status == "ESCROW_HELD" and d.row.paid_at
    # 은행 입금 오류: 입금이 취소되면 다시 입금 대기로
    assert _deposit_callback(d, "WAITING_FOR_DEPOSIT", "WAITING_FOR_DEPOSIT").status_code == 200
    assert (d.row.status, d.row.paid_at) == ("WAITING_DEPOSIT", None)


def test_expired_deposit_closes_payment_but_keeps_transaction(deal):
    d = waiting(deal())
    assert _deposit_callback(d, "EXPIRED", "EXPIRED").status_code == 200
    assert d.row.status == "CANCELLED" and tx_of(d).status == "CONFIRMED"
    assert d.prepare().status_code == 200  # 새 주문으로 다시 결제할 수 있다


def test_webhook_can_issue_virtual_account_before_client_confirms(deal):
    d = deal()
    d.prepare()
    remote = {
        "orderId": d.order_id, "status": "WAITING_FOR_DEPOSIT", "totalAmount": d.price, "method": "가상계좌",
        "virtualAccount": {"bankCode": "88", "accountNumber": "56200000000001", "dueDate": "2027-01-03T23:59:59"},
    }
    with patch.object(settings, "PG_MODE", "production"), patch.object(pg_provider, "get_payment", return_value=remote):
        assert _webhook(d.client, {"eventType": "PAYMENT_STATUS_CHANGED", "data": {
            "orderId": d.order_id, "paymentKey": d.key, "status": "WAITING_FOR_DEPOSIT",
        }}).status_code == 200
    row = d.row
    assert (row.status, row.virtual_bank_code, row.virtual_account_number) == ("WAITING_DEPOSIT", "88", "56200000000001")
    # dueDate는 한국 시간이다
    assert svc.as_utc(row.deposit_due_at) == datetime(2027, 1, 3, 14, 59, 59, tzinfo=timezone.utc)
    assert d.confirm().json()["data"]["status"] == "WAITING_DEPOSIT"


# ─── 환불 ────────────────────────────────────────────────────────────────────

def test_cancel_before_deposit_needs_no_refund_account(deal):
    d = waiting(deal())
    with patch.object(pg_provider, "cancel") as call:
        assert d.cancel().json()["data"]["status"] == "CANCELLED"
    assert call.call_args.kwargs["refund_account"] is None
    assert tx_of(d).status == "CONFIRMED"


def test_cancel_after_deposit_uses_registered_refund_account(client, deal, db):
    d = deposited(deal())
    assert d.cancel().status_code == 409  # 환불 계좌 먼저
    assert d.row.status == "ESCROW_HELD"

    assert refund_account(d, headers=d.seller_h).status_code == 403
    assert refund_account(d, bankCode="99").status_code == 422
    assert refund_account(d, accountNumber="12a").status_code == 422
    data = refund_account(d).json()["data"]
    assert data["refundAccountRegistered"] is True
    assert "110123456789" not in str(data) and "110123456789" not in d.row.refund_account_enc

    with patch.object(pg_provider, "cancel") as call:
        assert d.cancel().json()["data"]["status"] == "REFUNDED"
    assert call.call_args.kwargs["refund_account"] == RefundAccount("88", "110123456789", "김구매")


def test_refund_account_only_for_paid_virtual_account(deal):
    assert refund_account(deal().held()).status_code == 400
    assert refund_account(waiting(deal())).status_code == 409


def test_refund_releases_listing(deal, db):
    d = deal().held()
    d.tx.material.status = "RESERVED"
    db.commit()
    assert d.cancel().status_code == 200
    assert tx_of(d).status == "CANCELLED" and tx_of(d).material.status == "ACTIVE"
    assert notified(d, d.buyer) == ["환불이 접수되었어요"]
    assert notified(d, d.seller) == ["결제가 완료되었어요", "거래가 환불되었어요"]


def test_dispute_refund_waits_for_refund_account(client, deal, admin_headers, moderator_headers):
    d = deposited(deal())
    assert d.dispute(headers=d.seller_h).status_code == 200
    listed = client.get(f"{ADMIN}/payments/disputes", headers=moderator_headers).json()["data"]
    assert [p["id"] for p in listed["items"]] == [d.id] and listed["items"][0]["materialTitle"] == "H빔"
    assert client.get(f"{ADMIN}/payments/disputes", headers=d.buyer_h).status_code == 403

    def resolve():
        return client.post(
            f"{ADMIN}/payments/{d.id}/resolve-dispute", headers=admin_headers, json={"resolution": "REFUNDED"},
        )

    assert resolve().status_code == 409
    assert refund_account(d).status_code == 200
    assert resolve().json()["data"]["status"] == "REFUNDED"
    assert tx_of(d).status == "CANCELLED"


# ─── 거래·매물 연동 ──────────────────────────────────────────────────────────

def test_purchase_confirmation_completes_transaction(client, deal):
    d = deal().held()
    listed = client.get("/api/v1/transactions/", headers=d.buyer_h).json()["data"]
    assert listed[0]["payment"] == {"id": d.id, "status": "ESCROW_HELD"}

    d.deliver()
    assert d.purchase().status_code == 200
    tx = tx_of(d)
    assert (tx.status, tx.material.status) == ("COMPLETED", "SOLD")
    assert notified(d, d.buyer) == ["자재가 전달되었어요"]
    assert notified(d, d.seller) == ["결제가 완료되었어요", "구매가 확정되었어요"]


def test_purchase_confirmation_survives_stock_problem(deal, db):
    """재고가 맞지 않아 거래 완료가 실패해도 구매확정(대금)은 되돌리지 않는다."""
    d = deal().delivered()
    tx_of(d).quantity = 99
    db.commit()
    assert d.purchase().status_code == 200
    assert d.row.status == "CONFIRMED" and tx_of(d).status == "CONFIRMED"


@pytest.mark.parametrize("prepare", [waiting, Deal.held, Deal.delivered])
def test_paid_transaction_cannot_end_outside_payment(client, deal, prepare):
    d = prepare(deal())
    for headers in (d.buyer_h, d.seller_h):
        assert client.patch(f"/api/v1/transactions/{d.tx_id}/complete", headers=headers).status_code == 409
    res = client.patch(
        f"/api/v1/materials/{d.tx.material_id}/status", headers=d.seller_h, json={"status": "SOLD"},
    )
    assert res.status_code == 409, res.text
    assert tx_of(d).status == "CONFIRMED" and tx_of(d).material.status == "ACTIVE"


def test_ban_keeps_paid_transaction(client, deal, admin_headers):
    paid, unpaid = deal().held(), None
    unpaid = deal(seller=(paid.seller, paid.seller_h))
    res = client.post(f"/api/v1/admin/users/{paid.seller.id}/sanctions", headers=admin_headers, json={
        "sanctionType": "BAN", "reason": "사기",
    })
    assert res.status_code in (200, 201), res.text
    assert (tx_of(paid).status, tx_of(unpaid).status) == ("CONFIRMED", "CANCELLED")


# ─── 자동 구매확정 예약 실행 ─────────────────────────────────────────────────

def test_auto_confirm_job_confirms_and_completes(deal, db):
    due, early = deal().delivered(), deal().delivered()
    due.row.auto_confirm_due_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db.commit()
    from app.tests.conftest import TestingSessionLocal
    with patch.object(auto_confirm, "SessionLocal", TestingSessionLocal):
        assert auto_confirm.run_once() == [due.id]
        assert auto_confirm.run_once() == []
    assert (due.row.status, early.row.status) == ("CONFIRMED", "DELIVERED")
    assert tx_of(due).status == "COMPLETED"
    assert notified(due, due.buyer)[-1] == "구매가 자동으로 확정되었어요"


def test_auto_confirm_loop_survives_errors_and_stops():
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("db down")

    async def scenario():
        with patch.object(auto_confirm, "run_once", flaky), \
                patch.object(settings, "AUTO_CONFIRM_INTERVAL_MINUTES", 0.0002):
            task = auto_confirm.start()
            for _ in range(200):
                await asyncio.sleep(0.01)
                if len(calls) >= 2:
                    break
            await auto_confirm.stop(task)
            assert task.cancelled()
        with patch.object(settings, "AUTO_CONFIRM_INTERVAL_MINUTES", 0):
            assert auto_confirm.start() is None
        await auto_confirm.stop(None)

    asyncio.run(scenario())
    assert len(calls) >= 2


# ─── 정산 계좌 ───────────────────────────────────────────────────────────────

BUSINESS = {
    "businessType": "INDIVIDUAL_BUSINESS", "businessNumber": "120-88-00767",
    "companyName": "반월철강", "representativeName": "김판매", "businessAddress": "경기 안산시 단원구 1",
}


def test_payout_account_is_masked_and_encrypted(client, db, deal):
    d = deal(registered=False)
    assert client.get(f"{PAY}/payout-account", headers=d.seller_h).json()["data"] is None
    data = register_account(client, d.seller_h).json()["data"]
    assert (data["bankName"], data["accountLast4"], data["phone"]) == ("신한은행", "6789", "01012345678")
    assert data["businessNumber"] is None and "110123456789" not in str(data)
    row = db.query(SellerPayoutAccount).filter_by(user_id=d.seller.id).one()
    assert "110123456789" not in row.account_number_enc
    assert crypto.decrypt_pii(row.account_number_enc) == "110123456789"

    # 다시 등록하면 같은 행을 바꾼다
    data = register_account(client, d.seller_h, accountNumber="3333012345678", bankCode="90", **BUSINESS).json()["data"]
    assert (data["bankName"], data["accountLast4"], data["businessNumber"]) == ("카카오뱅크", "5678", "1208800767")
    db.expire_all()
    assert db.query(SellerPayoutAccount).filter_by(user_id=d.seller.id).count() == 1


@pytest.mark.parametrize("over,status", [
    ({"bankCode": "99"}, 422), ({"accountNumber": "123"}, 422), ({"phone": "12"}, 422), ({"holderName": ""}, 422),
    ({"businessType": "CORPORATE"}, 422),  # 사업자 정보 누락
    ({**BUSINESS, "businessNumber": "120-88-00768"}, 400),  # 체크섬 오류
])
def test_payout_account_validation(client, deal, over, status):
    d = deal(registered=False)
    assert register_account(client, d.seller_h, **over).status_code == status
    assert client.get(f"{PAY}/payout-account", headers=d.seller_h).json()["data"] is None


def test_checkout_waits_for_seller_registration_and_shows_business_seller(client, deal):
    d = deal(registered=False)

    def info(headers):
        return client.get(f"{PAY}/seller-info", params={"transactionId": d.tx_id}, headers=headers)

    assert info(d.buyer_h).json()["data"]["registered"] is False
    assert d.prepare().status_code == 409
    register_account(client, d.seller_h)
    assert info(d.buyer_h).json()["data"] == {
        "registered": True, "businessType": "INDIVIDUAL", "companyName": None, "representativeName": None,
        "businessNumber": None, "businessAddress": None, "phone": None,  # 개인 판매자의 연락처는 숨긴다
    }
    register_account(client, d.seller_h, **BUSINESS)
    data = info(d.buyer_h).json()["data"]
    assert (data["companyName"], data["businessNumber"], data["phone"]) == ("반월철강", "1208800767", "01012345678")
    assert data["businessAddress"] and "accountLast4" not in data
    assert info(d.seller_h).status_code == 403
    assert d.prepare().status_code == 200


@pytest.mark.parametrize("enabled,price,reference", [
    (True, 1000, "transaction"), (False, 1000, "material"), (True, 0, "material"),
])
def test_seller_confirm_notification_opens_checkout_when_payable(client, deal, enabled, price, reference):
    d = deal()
    tx = d.db.get(Transaction, d.tx_id)
    tx.status, tx.price = "PENDING", price
    d.db.commit()
    with patch.multiple(settings, APP_ENV="test" if enabled else "prod", ALLOW_SANDBOX_PAYMENTS=False):
        assert client.patch(f"/api/v1/transactions/{d.tx_id}/confirm", headers=d.seller_h).status_code == 200
    d.db.expire_all()
    sent = d.db.query(Notification).filter_by(user_id=d.buyer.id).order_by(Notification.id.desc()).first()
    expected_id = d.tx_id if reference == "transaction" else tx.material_id
    assert (sent.reference_type, sent.reference_id) == (reference, expected_id)
    assert ("안전결제" in sent.body) == (reference == "transaction")


def test_pii_key_required_outside_local(client, deal):
    d = deal()
    with patch.multiple(settings, APP_ENV="prod", PII_ENCRYPTION_KEY=None):
        assert register_account(client, d.seller_h).status_code == 503
    for bad in ("not base64!", base64.b64encode(b"short").decode()):
        with patch.object(settings, "PII_ENCRYPTION_KEY", bad), pytest.raises(crypto.CryptoConfigError):
            crypto.encrypt_pii("1")
    with patch.object(settings, "PII_ENCRYPTION_KEY", base64.b64encode(b"k" * 32).decode()):
        token = crypto.encrypt_pii("1")
        assert crypto.decrypt_pii(token) == "1" and crypto.encrypt_pii("1") != token
    with pytest.raises(crypto.CryptoConfigError):  # 다른 키
        crypto.decrypt_pii(token)


# ─── 지급 상태 ───────────────────────────────────────────────────────────────

class _Provider:
    def __init__(self, *results):
        self.results, self.requests = list(results), []

    def request(self, payout):
        self.requests.append(payout)
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def _payout_event(client, ref, status, **over):
    return _webhook(client, {"eventType": "payout.changed", "eventId": "e", "entityType": "payout", "entityBody": {
        "id": "FPA_1", "refPayoutId": ref, "status": status, **over,
    }})


def test_payout_requires_account_and_provider(client, db, deal, admin_headers):
    d = deal().confirmed()
    db.query(SellerPayoutAccount).filter_by(user_id=d.seller.id).delete()  # 결제 뒤에 계좌가 없어진 경우
    db.commit()
    client.post(f"{ADMIN}/settlements/aggregate", headers=admin_headers)
    sid = d.row.settlement_id
    assert client.get(f"{ADMIN}/settlements/{sid}", headers=admin_headers).json()["data"][
        "payoutAccountRegistered"] is False
    assert _process(client, admin_headers, sid).status_code == 409
    register_account(client, d.seller_h)
    with patch.object(settings, "PG_MODE", "production"):  # 지급대행 연결 전
        assert _process(client, admin_headers, sid).status_code == 503
    data = _process(client, admin_headers, sid).json()["data"]
    assert (data["status"], data["bankName"], data["accountNumber"]) == ("COMPLETED", "신한은행", "****6789")


def test_payout_failure_then_retry_then_webhook(client, db, deal, admin_headers):
    d = deal(price=10_000).confirmed()
    sid = _settle(client, admin_headers, d)
    provider = _Provider(PayoutProviderError("계좌 오류"), PayoutResult("PAYING", id="FPA_1"))
    with patch.object(svc, "get_payout_provider", return_value=provider):
        failed = _process(client, admin_headers, sid).json()["data"]
        assert (failed["status"], failed["payoutFailureReason"]) == ("FAILED", "계좌 오류")
        assert d.row.status == "CONFIRMED"
        assert client.get(f"{ADMIN}/settlements/summary", headers=admin_headers).json()["data"]["failedCount"] == 1

        paying = _process(client, admin_headers, sid).json()["data"]
        assert (paying["status"], paying["payoutFailureReason"], paying["processedAt"]) == ("PAYING", None, None)
        assert _process(client, admin_headers, sid).status_code == 409  # 결과를 기다리는 동안 다시 보내지 않는다

    old, new = provider.requests
    assert old.ref != new.ref and new.amount == 9_650 and new.seller_id.startswith("sandbox-sh")

    assert _payout_event(client, old.ref, "COMPLETED").status_code == 200  # 지난 시도의 결과는 무시한다
    assert _payout_event(client, new.ref, "IN_PROGRESS").status_code == 200
    db.expire_all()
    assert db.get(Settlement, sid).status == "PAYING"
    assert _payout_event(client, new.ref, "COMPLETED").status_code == 200
    db.expire_all()
    assert db.get(Settlement, sid).status == "COMPLETED" and d.row.status == "SETTLED"
    assert _payout_event(client, new.ref, "FAILED").status_code == 200  # 끝난 정산은 되돌리지 않는다
    db.expire_all()
    assert db.get(Settlement, sid).status == "COMPLETED"


def test_payout_webhook_failure_and_other_events(client, db, deal, admin_headers):
    d = deal().confirmed()
    sid = _settle(client, admin_headers, d)
    with patch.object(svc, "get_payout_provider", return_value=_Provider(PayoutResult("PAYING"))) as p:
        _process(client, admin_headers, sid)
        ref = p.return_value.requests[0].ref
    assert _payout_event(client, ref, "FAILED", error={"code": "X", "message": "예금주 불일치"}).status_code == 200
    db.expire_all()
    assert (db.get(Settlement, sid).status, db.get(Settlement, sid).payout_failure_reason) == ("FAILED", "예금주 불일치")
    assert _payout_event(client, None, "FAILED").status_code == 400
    assert _webhook(client, {"eventType": "seller.changed", "entityBody": {"id": "s"}}).status_code == 200


def test_payout_keeps_paying_when_response_is_lost(client, db, deal, admin_headers):
    """응답을 못 받으면 실패로 보지 않는다. 돈이 나갔을 수 있어 다시 보내면 안 된다."""
    d = deal().confirmed()
    sid = _settle(client, admin_headers, d)
    with patch.object(svc, "get_payout_provider", return_value=_Provider(TimeoutError())), pytest.raises(TimeoutError):
        svc.process_settlement(db, db.query(User).filter_by(id=d.seller.id).one(), None, sid)
    db.rollback()
    assert db.get(Settlement, sid).status == "PAYING"
    assert _process(client, admin_headers, sid).status_code == 409


# ─── PG 어댑터 ───────────────────────────────────────────────────────────────

def test_adapter_virtual_account_approval_and_refund():
    toss = TossPaymentsProvider()
    body = {
        "status": "WAITING_FOR_DEPOSIT", "totalAmount": 100, "method": "가상계좌",
        "virtualAccount": {"bankCode": "20", "accountNumber": "1", "dueDate": "2027-01-03T23:59:59+09:00"},
    }
    with patch("app.services.pg_provider.httpx.post") as post, \
            patch.object(settings, "PG_MODE", "production"), patch.object(settings, "TOSS_SECRET_KEY", "sk"):
        post.return_value = _Response(body)
        approval = toss.confirm(payment_key="pk", order_id="o", amount=100)
        assert approval == PGApproval("WAITING_FOR_DEPOSIT", "VIRTUAL_ACCOUNT", VirtualAccount(
            "20", "1", approval.virtual_account.due_at,
        ))
        assert approval.virtual_account.due_at == datetime(2027, 1, 3, 14, 59, 59, tzinfo=timezone.utc)
        post.return_value = _Response({**body, "virtualAccount": None})
        with pytest.raises(PGProviderError):
            toss.confirm(payment_key="pk", order_id="o", amount=100)

        post.return_value = _Response({"status": "CANCELED"})
        toss.cancel(payment_key="pk", reason="r", refund_account=RefundAccount("88", "123", "김구매"))
        assert post.call_args.kwargs["json"]["refundReceiveAccount"] == {
            "bank": "88", "accountNumber": "123", "holderName": "김구매",
        }
        first_key = post.call_args.kwargs["headers"]["Idempotency-Key"]
        toss.cancel(payment_key="pk", reason="r", refund_account=RefundAccount("88", "124", "김구매"))
        assert post.call_args.kwargs["headers"]["Idempotency-Key"] != first_key
        toss.cancel(payment_key="pk", reason="r")
        assert "refundReceiveAccount" not in post.call_args.kwargs["json"]


@pytest.mark.parametrize("method,code", [
    ("계좌이체", "TRANSFER"), ("가상계좌", "VIRTUAL_ACCOUNT"), ("카드", "CARD"), ("휴대폰", "OTHER"), (None, "OTHER"),
])
def test_payment_method_mapping(method, code):
    assert parse_approval({"status": "DONE", "method": method}).method == code
