"""에스크로 결제·정산·세금계산서 (SH-24~SH-27) — .harness/plan.md AC-2~AC-5, AC-7.

테스트 DB는 세션 전체가 공유하므로 테스트마다 새 구매자·판매자·거래를 만든다.
"""

import base64
import hashlib
import hmac
import json
import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from itertools import count
from unittest.mock import patch

import httpx
import pytest

from app.core.config import settings
from app.core.security import create_access_token
from app.models.admin import AdminAuditLog
from app.models.material import Material
from app.models.payment import CommissionSetting, Payment, SellerPayoutAccount, Settlement, TaxInvoice
from app.models.transaction import Transaction
from app.models.user import User
from app.services import payment_service as svc
from app.services.pg_provider import PGApproval, PGProviderError, TossPaymentsProvider, pg_provider
from app.services import tax_invoice_service as tax
from app.services.tax_invoice_provider import SandboxTaxInvoiceProvider, TaxInvoiceProviderError

PAY = "/api/v1/payments"
ADMIN = "/api/v1/admin"
SECRET = "whsec-test"
_seq = count()


@pytest.fixture(autouse=True)
def _clean_tables(db):
    """집계·자동확정·설정은 전역이라 앞 테스트의 행이 새지 않게 이 기능의 테이블을 비운다."""
    db.rollback()
    # 결제 id가 1부터 다시 시작하므로 같은 id를 가리키는 감사 기록도 함께 비운다
    for model in (TaxInvoice, Payment, Settlement, CommissionSetting, SellerPayoutAccount, AdminAuditLog):
        db.query(model).delete()
    db.commit()
    yield


def _user(db) -> tuple[User, dict]:
    user = User(email=f"pay{next(_seq)}@example.com", hashed_password="x", name="결제테스트", is_active=True)
    db.add(user)
    db.commit()
    return user, {"Authorization": f"Bearer {create_access_token(subject=user.id)}"}


class Deal:
    """거래 1건과 그 결제를 원하는 상태까지 API로 진행시킨다."""

    def __init__(self, client, db, price=10_000, status="CONFIRMED", seller=None, registered=True):
        self.client, self.db, self.price = client, db, price
        self.seller, self.seller_h = seller or _user(db)
        self.buyer, self.buyer_h = _user(db)
        if registered and not db.query(SellerPayoutAccount).filter_by(user_id=self.seller.id).count():
            assert register_account(client, self.seller_h).status_code == 200
        material = Material(
            title="H빔", description="d", price=price, seller_id=self.seller.id, category="건축자재",
            location_address="서울", location_lat=37.5, location_lng=127.0, status="ACTIVE",
        )
        db.add(material)
        db.commit()
        self.tx = Transaction(
            material_id=material.id, seller_id=self.seller.id, buyer_id=self.buyer.id, price=price, status=status,
        )
        db.add(self.tx)
        db.commit()
        self.tx_id = self.tx.id
        self.key = f"pk-{self.tx_id}"

    def prepare(self, amount=None, headers=None):
        res = self.client.post(f"{PAY}/prepare", headers=headers or self.buyer_h, json={
            "transactionId": self.tx_id, "amount": self.price if amount is None else amount,
        })
        if res.status_code == 200:
            self.id, self.order_id = res.json()["data"]["id"], res.json()["data"]["orderId"]
        return res

    def confirm(self, key=None, amount=None, headers=None):
        return self.client.post(f"{PAY}/confirm", headers=headers or self.buyer_h, json={
            "orderId": self.order_id, "paymentKey": key or self.key,
            "amount": self.price if amount is None else amount,
        })

    def cancel(self, headers=None):
        return self.client.post(f"{PAY}/cancel", headers=headers or self.buyer_h, json={"orderId": self.order_id})

    def deliver(self, kind="DIRECT", headers=None):
        return self.client.post(
            f"{PAY}/{self.id}/deliver", headers=headers or self.seller_h, json={"deliveryType": kind},
        )

    def purchase(self, headers=None):
        return self.client.post(f"{PAY}/{self.id}/confirm-purchase", headers=headers or self.buyer_h)

    def dispute(self, headers=None):
        return self.client.post(f"{PAY}/{self.id}/dispute", headers=headers or self.buyer_h, json={"reason": "파손"})

    def webhook(self, status, **over):
        return _webhook(self.client, {
            "orderId": self.order_id, "status": status, "paymentKey": self.key, "totalAmount": self.price, **over,
        })

    @property
    def row(self) -> Payment:
        self.db.expire_all()
        return self.db.get(Payment, self.id)

    def force(self, status):
        """도달 경로와 무관하게 전이 거부만 검사할 때 상태를 직접 넣는다."""
        self.row.status = status
        self.db.commit()
        return self

    def held(self):
        assert self.prepare().status_code == 200
        assert self.confirm().status_code == 200
        return self

    def delivered(self, kind="DIRECT"):
        assert self.held().deliver(kind).status_code == 200
        return self

    def confirmed(self):
        assert self.delivered().purchase().status_code == 200
        return self


@pytest.fixture
def deal(client, db):
    return lambda **kw: Deal(client, db, **kw)


def _sent_at(**ago) -> str:
    return (datetime.now(timezone.utc) - timedelta(**ago)).isoformat()


def _sign(raw: bytes, sent_at: str, secret=SECRET) -> str:
    """토스 규격: v1:base64(HMAC-SHA256(보안 키, "{원문}:{전송 시각}"))"""
    digest = hmac.new(secret.encode(), raw + b":" + sent_at.encode(), hashlib.sha256).digest()
    return "v1:" + base64.b64encode(digest).decode()


def _post_webhook(client, raw: bytes, signature=None, sent_at=None):
    headers = {"tosspayments-webhook-signature": signature, "tosspayments-webhook-transmission-time": sent_at}
    with patch.object(settings, "TOSS_WEBHOOK_SECRET", SECRET):
        return client.post(
            f"{PAY}/webhook/toss", content=raw, headers={k: v for k, v in headers.items() if v is not None},
        )


def _webhook(client, payload):
    raw, sent_at = json.dumps(payload, indent=1).encode(), _sent_at()  # 재직렬화하면 달라지는 원문
    return _post_webhook(client, raw, _sign(raw, sent_at), sent_at)


def _audits(db, action, target_id) -> int:
    db.expire_all()
    return db.query(AdminAuditLog).filter_by(action=action, target_id=target_id).count()


def _settle(client, admin_headers, deal_) -> int:
    """집계 후 deal_이 묶인 정산 id. 지급할 수 있게 판매자 정산 계좌도 등록해 둔다."""
    assert register_account(client, deal_.seller_h).status_code == 200
    assert client.post(f"{ADMIN}/settlements/aggregate", headers=admin_headers).status_code == 200
    return deal_.row.settlement_id


BUSINESS = {
    "businessType": "INDIVIDUAL_BUSINESS", "businessNumber": "120-88-00767",
    "companyName": "반월철강", "representativeName": "김판매", "businessAddress": "경기 안산시 단원구 1",
}


def register_account(client, headers, **over):
    return client.put(f"{PAY}/payout-account", headers=headers, json={
        "businessType": "INDIVIDUAL", "phone": "010-1234-5678", "bankCode": "88",
        "accountNumber": "110-123-456789", "holderName": "김판매", **over,
    })


def _process(client, headers, settlement_id):
    return client.post(f"{ADMIN}/settlements/{settlement_id}/process", headers=headers)


def _issue(client, headers, **body):
    return client.post(f"{ADMIN}/tax-invoices/issue", headers=headers, json=body)


# ─── 수수료 계산 ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("amount,rate,minimum,expected", [
    (10_000, "3.50", 0, 350),
    (100, "3.50", 0, 4),  # 3.5 → half-up (은행가 반올림이면 4, 아래 300원에서 갈린다)
    (300, "3.50", 0, 11),  # 10.5 → 11 (은행가 반올림이면 10)
    (10_000, "3.50", 1_000, 1_000),  # 최소 수수료
    (500, "3.50", 1_000, 500),  # 수수료는 결제금액을 넘지 않는다
    (10_000, "0", 0, 0),
])
def test_commission_rounding(amount, rate, minimum, expected):
    assert svc.calculate_commission(amount, Decimal(rate), minimum) == expected


# ─── AC-2 prepare ────────────────────────────────────────────────────────────

def test_prepare_creates_pending_with_commission_snapshot(deal):
    d = deal()
    data = d.prepare().json()["data"]
    assert data["status"] == "PENDING"
    assert (data["amount"], data["commissionRate"], data["commissionAmount"]) == (10_000, 3.5, 350)
    assert data["pgProvider"] == "sandbox"
    assert d.tx.status == "CONFIRMED"  # 거래 상태 머신은 건드리지 않는다


def test_prepare_rejections(client, deal):
    d = deal()
    assert d.prepare(headers=d.seller_h).status_code == 403
    assert d.prepare(amount=9_999).status_code == 400
    assert deal(price=0).prepare().status_code == 400
    assert deal(status="CANCELLED").prepare().status_code == 409
    assert deal(status="COMPLETED").prepare().status_code == 409
    assert client.post(
        f"{PAY}/prepare", headers=d.buyer_h, json={"transactionId": 10**8, "amount": 1},
    ).status_code == 404
    assert client.post(f"{PAY}/prepare", json={"transactionId": d.tx_id, "amount": 1}).status_code in (401, 403)


@pytest.mark.parametrize("status", [
    "WAITING_DEPOSIT", "ESCROW_HELD", "DELIVERED", "CONFIRMED", "DISPUTED", "SETTLED",
])
def test_prepare_blocked_while_payment_active(deal, status):
    d = deal()
    d.prepare()
    d.force(status)
    assert d.prepare().status_code == 409


@pytest.mark.parametrize("status", ["CANCELLED", "REFUNDED"])
def test_prepare_allowed_after_cancel_or_refund(deal, status):
    d = deal()
    first = d.prepare().json()["data"]["orderId"]
    d.force(status)
    res = d.prepare()
    assert res.status_code == 200 and res.json()["data"]["orderId"] != first


def test_prepare_race_hits_unique_index(deal, db):
    """사전 검사를 둘 다 통과한 동시 요청: uq_payments_active_transaction → 409."""
    d = deal()
    d.prepare()
    with patch.object(svc, "_active_payment", return_value=None):
        assert d.prepare().status_code == 409
    assert db.query(Payment).filter_by(transaction_id=d.tx_id).count() == 1


def test_lock_refreshes_objects_already_in_session(deal, db):
    """세션에 읽어 둔 결제가 있어도 잠금 뒤에는 다른 요청이 바꾼 값을 본다(populate_existing)."""
    d = deal().held()
    stale = d.row
    assert stale.status == "ESCROW_HELD"
    db.connection().exec_driver_sql("UPDATE payments SET status = 'DISPUTED' WHERE id = ?", (d.id,))
    assert stale.status == "ESCROW_HELD"
    assert svc._lock_or_404(db, Payment, Payment.id == d.id).status == "DISPUTED"
    db.rollback()


# ─── AC-2 confirm ────────────────────────────────────────────────────────────

def test_confirm_holds_escrow_and_is_idempotent(deal):
    d = deal()
    d.prepare()
    with patch.object(pg_provider, "confirm", wraps=pg_provider.confirm) as call:
        assert d.confirm().json()["data"]["status"] == "ESCROW_HELD"
        assert d.confirm().status_code == 200  # 같은 키 재시도
        assert call.call_count == 1
    assert d.row.pg_payment_key == d.key and d.row.paid_at
    assert d.confirm(key="other").status_code == 409


def test_confirm_rejections(client, deal):
    d = deal()
    d.prepare()
    assert d.confirm(headers=d.seller_h).status_code == 403
    assert d.confirm(amount=1).status_code == 400
    assert d.row.status == "PENDING"
    d.force("DELIVERED")
    assert d.confirm().status_code == 409
    d.order_id = "SH-none"
    assert d.confirm().status_code == 404


def test_confirm_provider_failure_keeps_pending(deal):
    d = deal()
    d.prepare()
    with patch.object(pg_provider, "confirm", side_effect=PGProviderError("거절")):
        assert d.confirm().status_code == 502
    assert (d.row.status, d.row.pg_payment_key) == ("PENDING", None)


# ─── AC-2 cancel ─────────────────────────────────────────────────────────────

def test_cancel_pending_does_not_call_pg(deal):
    d = deal()
    d.prepare()
    with patch.object(pg_provider, "cancel") as call:
        assert d.cancel().json()["data"]["status"] == "CANCELLED"
    call.assert_not_called()
    assert d.row.cancelled_at


def test_cancel_held_refunds_through_pg(deal):
    d = deal().held()
    with patch.object(pg_provider, "cancel") as call:
        assert d.cancel().json()["data"]["status"] == "REFUNDED"
    assert call.call_args.kwargs["payment_key"] == d.key


def test_cancel_provider_failure_keeps_escrow(deal, db, admin_headers):
    d = deal().held()
    with patch.object(pg_provider, "cancel", side_effect=PGProviderError("거절")):
        assert d.cancel(headers=admin_headers).status_code == 502
    assert d.row.status == "ESCROW_HELD"
    assert _audits(db, "CANCEL_PAYMENT", d.id) == 0


@pytest.mark.parametrize("status", ["DELIVERED", "CONFIRMED", "SETTLED", "DISPUTED", "CANCELLED", "REFUNDED"])
def test_cancel_rejected_in_later_states(deal, status):
    assert deal().held().force(status).cancel().status_code == 409


def test_cancel_permissions_and_audit(deal, db, admin_headers, moderator_headers):
    d = deal().held()
    assert d.cancel(headers=d.seller_h).status_code == 403
    assert d.cancel(headers=moderator_headers).status_code == 403
    assert d.cancel(headers=admin_headers).status_code == 200
    assert _audits(db, "CANCEL_PAYMENT", d.id) == 1


# ─── 운영 환경 샌드박스 결제 차단 ────────────────────────────────────────────

@pytest.mark.parametrize("env", ["prod", "PROD", "stage", "dev"])
def test_sandbox_payments_blocked_outside_local(deal, env):
    fresh, pending, held = deal(), deal(), deal().held()
    pending.prepare()
    with patch.object(settings, "APP_ENV", env), patch.object(settings, "PG_MODE", "sandbox"), \
            patch.object(settings, "ALLOW_SANDBOX_PAYMENTS", False):
        for res in (fresh.prepare(), pending.confirm(), held.cancel()):
            assert res.status_code == 503
            assert res.json()["detail"] == "Sandbox payments are disabled in non-local environments"
    assert (pending.row.status, held.row.status) == ("PENDING", "ESCROW_HELD")
    assert fresh.prepare().status_code == 200  # 차단된 요청은 결제 행을 남기지 않았다


@pytest.mark.parametrize("env,mode,allow", [
    ("prod", "sandbox", True), ("prod", "production", False), ("LOCAL", "sandbox", False), ("test", "sandbox", False),
])
def test_payments_open_when_guard_does_not_apply(deal, env, mode, allow):
    d = deal()
    with patch.object(settings, "APP_ENV", env), patch.object(settings, "PG_MODE", mode), \
            patch.object(settings, "ALLOW_SANDBOX_PAYMENTS", allow), \
            patch.multiple(settings, TOSS_SECRET_KEY="sk", TOSS_CLIENT_KEY="ck", TOSS_WEBHOOK_SECRET=SECRET), \
            patch.object(pg_provider, "confirm", return_value=PGApproval("DONE", "TRANSFER")), \
            patch.object(pg_provider, "cancel"):
        assert d.held().cancel().json()["data"]["status"] == "REFUNDED"


@pytest.mark.parametrize("var", ["RAILWAY_ENVIRONMENT", "RAILWAY_ENVIRONMENT_NAME"])
def test_sandbox_payments_blocked_on_railway_even_if_app_env_is_local(deal, var):
    """APP_ENV를 빠뜨려 기본값 local로 배포돼도 막는다."""
    fresh, pending, held = deal(), deal(), deal().held()
    pending.prepare()
    with patch.object(settings, "APP_ENV", "local"), patch.object(settings, "PG_MODE", "sandbox"), \
            patch.dict(os.environ, {var: "production"}):
        with patch.object(settings, "ALLOW_SANDBOX_PAYMENTS", False):
            for res in (fresh.prepare(), pending.confirm(), held.cancel()):
                assert res.status_code == 503
        assert (pending.row.status, held.row.status) == ("PENDING", "ESCROW_HELD")
        with patch.object(settings, "ALLOW_SANDBOX_PAYMENTS", True):
            for res in (fresh.prepare(), pending.confirm(), held.cancel()):
                assert res.status_code == 200


def test_sandbox_payments_not_allowed_by_default():
    assert type(settings).model_fields["ALLOW_SANDBOX_PAYMENTS"].default is False


# ─── AC-2 webhook ────────────────────────────────────────────────────────────

RAW = b'{"orderId": "SH-none", "status": "DONE"}'  # 서명을 통과하면 404


@pytest.mark.parametrize("secret", [None, ""])
def test_webhook_fails_closed_without_secret(client, secret):
    sent_at = _sent_at()
    with patch.object(settings, "TOSS_WEBHOOK_SECRET", secret):
        res = client.post(f"{PAY}/webhook/toss", content=RAW, headers={
            "tosspayments-webhook-signature": _sign(RAW, sent_at, secret=""),
            "tosspayments-webhook-transmission-time": sent_at,
        })
    assert res.status_code == 503


def test_webhook_signature_known_vector():
    """테스트 헬퍼와 구현이 같은 실수를 하지 않게 openssl로 따로 만든 값과 맞춘다."""
    sent_at = "2026-12-30T15:00:00+09:00"
    signature = "v1:rJ2atj3RtCofdsvzk54xU6whwAwrmBuiKcf3wKrAmYw="
    with patch("app.services.pg_provider.datetime", wraps=datetime) as clock:
        clock.now.return_value = datetime(2026, 12, 30, 6, 0, tzinfo=timezone.utc)
        assert pg_provider.verify_webhook(b'{"a": 1}', signature, SECRET, sent_at)
        assert not pg_provider.verify_webhook(b'{"a": 1}', signature, "", sent_at)


def test_webhook_signature_key_rotation(client):
    sent_at = _sent_at()
    old, new = _sign(RAW, sent_at, secret="old-key"), _sign(RAW, sent_at)
    for header in (new, f"{old},{new}", f"{new}, {old}", f"v1:%%%, {new}"):
        assert _post_webhook(client, RAW, header, sent_at).status_code == 404, header
    assert _post_webhook(client, RAW, f"{old},{old}", sent_at).status_code == 401


def test_webhook_rejects_bad_signature(client):
    sent_at = _sent_at()
    good = _sign(RAW, sent_at)
    hex_digest = hmac.new(SECRET.encode(), RAW, hashlib.sha256).hexdigest()
    for header in (
        None, "", "v1:", "v1:%%%", "v1:abc", "v1:한글".encode(), good.removeprefix("v1:"),
        good.replace("v1:", "v2:"), good.replace("v1:", "v1:!"),  # 느슨한 base64 디코딩이면 통과한다
        hex_digest, f"v1:{hex_digest}",
    ):
        assert _post_webhook(client, RAW, header, sent_at).status_code == 401, header


def test_webhook_signature_covers_exact_raw_body(client):
    sent_at = _sent_at()
    compact = json.dumps(json.loads(RAW), separators=(",", ":")).encode()
    assert compact != RAW
    assert _post_webhook(client, compact, _sign(RAW, sent_at), sent_at).status_code == 401


def test_webhook_rejects_replay_and_bad_transmission_time(client):
    naive = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
    for sent_at in ("", "not-a-time", naive, _sent_at(seconds=310), _sent_at(seconds=-310)):
        assert _post_webhook(client, RAW, _sign(RAW, sent_at), sent_at).status_code == 401, sent_at
    now = _sent_at()
    assert _post_webhook(client, RAW, _sign(RAW, now)).status_code == 401  # 헤더 누락
    assert _post_webhook(client, RAW, _sign(RAW, _sent_at(minutes=10)), now).status_code == 401  # 시각만 바꿔 재전송
    kst = datetime.now(timezone(timedelta(hours=9))).isoformat()
    for sent_at in (_sent_at(seconds=280), _sent_at(seconds=-280), now.replace("+00:00", "Z"), kst):
        assert _post_webhook(client, RAW, _sign(RAW, sent_at), sent_at).status_code == 404, sent_at


def test_webhook_signature_checked_before_payload(client):
    assert _post_webhook(client, b"not json").status_code == 401
    sent_at = _sent_at()
    assert _post_webhook(client, b"not json", _sign(b"not json", sent_at), sent_at).status_code == 400
    assert _webhook(client, ["x"]).status_code == 400
    assert _webhook(client, {"status": "DONE"}).status_code == 400


def test_webhook_done_then_client_confirm_is_idempotent(deal):
    d = deal()
    d.prepare()
    assert d.webhook("DONE").status_code == 200
    assert (d.row.status, d.row.pg_payment_key) == ("ESCROW_HELD", d.key)
    paid_at = d.row.paid_at
    assert paid_at
    with patch.object(pg_provider, "confirm") as call:
        assert d.confirm().status_code == 200
    call.assert_not_called()
    assert d.webhook("DONE").status_code == 200
    assert d.row.paid_at == paid_at


def test_webhook_accepts_nested_event_and_amount_key(client, deal):
    d = deal()
    d.prepare()
    res = _webhook(client, {"eventType": "PAYMENT_STATUS_CHANGED", "data": {
        "orderId": d.order_id, "status": "DONE", "paymentKey": d.key, "amount": d.price,
    }})
    assert res.status_code == 200 and d.row.status == "ESCROW_HELD"


def test_webhook_done_validates_amount_and_key(deal):
    d = deal()
    d.prepare()
    assert d.webhook("DONE", totalAmount=1).status_code == 400
    assert d.webhook("DONE", totalAmount=None).status_code == 400
    assert d.webhook("DONE", paymentKey=None).status_code == 400
    assert (d.row.status, d.row.pg_payment_key) == ("PENDING", None)


@pytest.mark.parametrize("status", [
    "ESCROW_HELD", "DELIVERED", "CONFIRMED", "SETTLED", "DISPUTED", "CANCELLED", "REFUNDED",
])
def test_webhook_done_never_moves_backwards(deal, status):
    d = deal()
    d.prepare()
    d.force(status)
    assert d.webhook("DONE").status_code == 200
    assert d.row.status == status


@pytest.mark.parametrize("before,after", [
    ("PENDING", "CANCELLED"), ("ESCROW_HELD", "REFUNDED"), ("DELIVERED", "DELIVERED"), ("CONFIRMED", "CONFIRMED"),
    ("SETTLED", "SETTLED"), ("DISPUTED", "DISPUTED"), ("CANCELLED", "CANCELLED"), ("REFUNDED", "REFUNDED"),
])
def test_webhook_canceled(deal, before, after):
    d = deal()
    d.prepare()
    d.force(before)
    assert d.webhook("CANCELED").status_code == 200
    assert d.row.status == after


# ─── AC-7 운영 웹훅: 토스 단건 조회 교차 검증 ────────────────────────────────

def _changed(d, remote, **over):
    """운영 모드에서 totalAmount 없는 PAYMENT_STATUS_CHANGED를 보낸다. remote는 단건 조회 결과(또는 예외)."""
    data = {"orderId": d.order_id, "status": "DONE", "paymentKey": d.key, **over}
    with patch.object(settings, "PG_MODE", "production"), \
            patch.object(pg_provider, "get_payment", side_effect=[remote]) as call:
        res = _webhook(d.client, {"eventType": "PAYMENT_STATUS_CHANGED", "data": data})
    return res, call


def _remote(d, **over):
    return {"orderId": d.order_id, "status": "DONE", "totalAmount": d.price, **over}


def test_production_webhook_done_uses_remote_payment(deal):
    d = deal()
    d.prepare()
    res, call = _changed(d, _remote(d))
    assert res.status_code == 200
    call.assert_called_once_with(payment_key=d.key)
    assert (d.row.status, d.row.pg_payment_key) == ("ESCROW_HELD", d.key) and d.row.paid_at


@pytest.mark.parametrize("over", [
    {"totalAmount": 1}, {"totalAmount": None}, {"orderId": "SH-other"}, {"orderId": None},
])
def test_production_webhook_rejects_remote_mismatch(deal, over):
    d = deal()
    d.prepare()
    # 본문이 맞는 금액을 주장해도 조회 결과가 우선한다
    assert _changed(d, _remote(d, **over), totalAmount=d.price)[0].status_code == 400
    assert (d.row.status, d.row.pg_payment_key) == ("PENDING", None)


def test_production_webhook_lookup_failure_keeps_state(deal):
    d = deal()
    d.prepare()
    assert _changed(d, PGProviderError("조회 실패"))[0].status_code == 502
    assert (d.row.status, d.row.pg_payment_key) == ("PENDING", None)


def test_production_webhook_remote_status_wins_over_body(deal):
    held, pending = deal().held(), deal()
    pending.prepare()
    # 본문은 DONE이지만 실제로는 취소된 결제
    assert _changed(held, _remote(held, status="CANCELED"))[0].status_code == 200
    assert held.row.status == "REFUNDED" and held.row.cancelled_at
    assert _changed(pending, _remote(pending, status="IN_PROGRESS"))[0].status_code == 200
    assert pending.row.status == "PENDING"


@pytest.mark.parametrize("key", [None, "", 1, "k" * 201])
def test_production_webhook_requires_payment_key(deal, key):
    d = deal()
    d.prepare()
    for status in ("DONE", "CANCELED"):
        res, call = _changed(d, _remote(d), status=status, paymentKey=key)
        assert res.status_code == 400
        call.assert_not_called()
    assert d.row.status == "PENDING"


# ─── AC-2 조회 ───────────────────────────────────────────────────────────────

def test_read_access(client, db, deal, moderator_headers):
    d = deal().held()
    _, stranger = _user(db)
    for headers, code in ((d.buyer_h, 200), (d.seller_h, 200), (moderator_headers, 200), (stranger, 403)):
        assert client.get(f"{PAY}/{d.id}", headers=headers).status_code == code
    assert client.get(f"{PAY}/{10**8}", headers=d.buyer_h).status_code == 404

    mine = client.get(f"{PAY}/mine", headers=d.seller_h).json()
    assert [p["id"] for p in mine["data"]] == [d.id] and mine["meta"]["totalCount"] == 1
    assert client.get(f"{PAY}/mine?role=buyer", headers=d.seller_h).json()["data"] == []
    assert client.get(f"{PAY}/mine", headers=stranger).json()["data"] == []


# ─── AC-3 에스크로 진행 ──────────────────────────────────────────────────────

@pytest.mark.parametrize("kind,days", [("DIRECT", 3), ("DELIVERY", 7)])
def test_deliver_sets_auto_confirm_deadline(deal, kind, days):
    row = deal().delivered(kind).row
    assert row.status == "DELIVERED" and row.delivery_type == kind
    assert row.auto_confirm_due_at - row.delivered_at == timedelta(days=days)


def test_deliver_uses_current_setting(client, deal, admin_headers):
    client.put(f"{ADMIN}/commission/settings", headers=admin_headers, json={"directAutoConfirmDays": 5})
    row = deal().delivered().row
    assert row.auto_confirm_due_at - row.delivered_at == timedelta(days=5)


def test_step_permissions_and_admin_audit(deal, db, admin_headers, moderator_headers):
    d = deal().held()
    for headers in (d.buyer_h, moderator_headers):
        assert d.deliver(headers=headers).status_code == 403
    assert d.deliver(headers=admin_headers).status_code == 200
    for headers in (d.seller_h, moderator_headers):
        assert d.purchase(headers=headers).status_code == 403
    assert d.dispute(headers=admin_headers).status_code == 403
    assert d.purchase(headers=admin_headers).status_code == 200
    assert _audits(db, "DELIVER_PAYMENT", d.id) == 1
    assert _audits(db, "CONFIRM_PURCHASE", d.id) == 1

    own = deal().confirmed()  # 당사자가 직접 하면 관리자 로그는 없다
    assert _audits(db, "DELIVER_PAYMENT", own.id) == _audits(db, "CONFIRM_PURCHASE", own.id) == 0


ALL = {"PENDING", "ESCROW_HELD", "DELIVERED", "CONFIRMED", "SETTLED", "DISPUTED", "CANCELLED", "REFUNDED"}


@pytest.mark.parametrize("step,allowed", [
    ("deliver", {"ESCROW_HELD"}), ("purchase", {"DELIVERED"}), ("dispute", {"ESCROW_HELD", "DELIVERED"}),
])
def test_illegal_transitions_conflict(deal, step, allowed):
    d = deal().held()
    for status in sorted(ALL - allowed):
        d.force(status)
        assert getattr(d, step)().status_code == 409, status
        assert d.row.status == status


def test_dispute_by_either_party(deal):
    for who in ("buyer_h", "seller_h"):
        d = deal().delivered()
        assert d.dispute(headers=getattr(d, who)).status_code == 200
        assert (d.row.status, d.row.dispute_reason) == ("DISPUTED", "파손")


def _resolve(client, headers, d, resolution):
    return client.post(
        f"{ADMIN}/payments/{d.id}/resolve-dispute", headers=headers, json={"resolution": resolution},
    )


def test_resolve_dispute(client, db, deal, admin_headers, moderator_headers):
    refund, keep = deal().delivered(), deal().delivered()
    assert _resolve(client, admin_headers, refund, "REFUNDED").status_code == 409  # 분쟁 전
    refund.dispute(), keep.dispute()
    assert _resolve(client, moderator_headers, refund, "REFUNDED").status_code == 403

    with patch.object(pg_provider, "cancel", side_effect=PGProviderError("거절")):
        assert _resolve(client, admin_headers, refund, "REFUNDED").status_code == 502
    assert refund.row.status == "DISPUTED" and _audits(db, "RESOLVE_DISPUTE", refund.id) == 0

    with patch.object(pg_provider, "cancel") as call:
        assert _resolve(client, admin_headers, refund, "REFUNDED").json()["data"]["status"] == "REFUNDED"
        assert _resolve(client, admin_headers, keep, "CONFIRMED").json()["data"]["status"] == "CONFIRMED"
    assert call.call_count == 1
    assert _audits(db, "RESOLVE_DISPUTE", refund.id) == _audits(db, "RESOLVE_DISPUTE", keep.id) == 1


KST = timezone(timedelta(hours=9))


@pytest.mark.parametrize("shape", [
    lambda t: t, lambda t: t.replace(tzinfo=None), lambda t: t.astimezone(KST),
], ids=["utc", "naive", "kst"])
def test_auto_confirm_only_due_and_undisputed(deal, db, shape):
    """SQLite의 naive 값과 어떤 형태의 now를 비교해도 UTC 기준으로 같은 결과여야 한다."""
    due, later, disputed = deal().delivered(), deal().delivered("DELIVERY"), deal().delivered()
    disputed.dispute()
    deadline = svc.as_utc(due.row.auto_confirm_due_at)

    before = svc.auto_confirm_due_payments(db, shape(deadline - timedelta(seconds=1)))
    assert due.id not in before and due.row.status == "DELIVERED"

    ids = svc.auto_confirm_due_payments(db, shape(deadline))
    assert due.id in ids and not {later.id, disputed.id} & set(ids)
    assert due.row.status == "CONFIRMED" and due.row.confirmed_at
    assert (later.row.status, disputed.row.status) == ("DELIVERED", "DISPUTED")


def test_auto_confirm_endpoint(client, db, deal, admin_headers, moderator_headers):
    d = deal().delivered()
    d.row.auto_confirm_due_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db.commit()
    url = f"{ADMIN}/settlements/auto-confirm"
    assert client.post(url, headers=moderator_headers).status_code == 403
    logs = _audits(db, "AUTO_CONFIRM_PAYMENTS", None)
    data = client.post(url, headers=admin_headers).json()["data"]
    assert d.id in data["paymentIds"] and data["confirmedCount"] == len(data["paymentIds"])
    assert _audits(db, "AUTO_CONFIRM_PAYMENTS", None) == logs + 1


# ─── AC-4 수수료 설정 ────────────────────────────────────────────────────────

def test_commission_settings_defaults_rbac_and_snapshot(client, db, deal, admin_headers, moderator_headers):
    url = f"{ADMIN}/commission/settings"
    data = client.get(url, headers=moderator_headers).json()["data"]
    data.pop("effectiveFrom")
    assert data == {
        "rate": 3.5, "minAmount": 0, "settlementCycle": "WEEKLY_THU", "directAutoConfirmDays": 3,
        "deliveryAutoConfirmDays": 7, "taxInvoiceMode": "PLATFORM_COMMISSION",
    }
    old = deal().held()
    assert client.get(url, headers=old.buyer_h).status_code == 403
    assert client.put(url, headers=moderator_headers, json={"rate": 5}).status_code == 403
    for bad in ({"rate": -1}, {"rate": 101}, {"rate": 3.555}, {"rate": None}, {"minAmount": -1},
                {"directAutoConfirmDays": 0}):
        assert client.put(url, headers=admin_headers, json=bad).status_code == 422, bad

    logs = db.query(AdminAuditLog).filter_by(action="UPDATE_COMMISSION_SETTING").count()
    data = client.put(url, headers=admin_headers, json={"rate": 5.25, "minAmount": 600}).json()["data"]
    assert (data["rate"], data["minAmount"], data["deliveryAutoConfirmDays"]) == (5.25, 600, 7)
    assert db.query(CommissionSetting).count() == 1
    assert db.query(AdminAuditLog).filter_by(action="UPDATE_COMMISSION_SETTING").count() == logs + 1

    assert (old.row.commission_rate, old.row.commission_amount) == (Decimal("3.50"), 350)
    assert deal().prepare().json()["data"]["commissionAmount"] == 600


# ─── AC-4 정산 ───────────────────────────────────────────────────────────────

def test_settlement_flow(client, db, deal, admin_headers, moderator_headers):
    first = deal(price=10_000).confirmed()
    seller = (first.seller, first.seller_h)
    second = deal(price=300, seller=seller).confirmed()
    disputed = deal(seller=seller).delivered()
    disputed.dispute()
    other = deal(price=20_000).confirmed()

    assert client.post(f"{ADMIN}/settlements/aggregate", headers=moderator_headers).status_code == 403
    summary = client.get(f"{ADMIN}/settlements/summary", headers=moderator_headers).json()["data"]
    assert summary["unsettledCount"] >= 3 and summary["disputedCount"] >= 1

    sid = _settle(client, admin_headers, first)
    assert second.row.settlement_id == sid
    assert disputed.row.settlement_id is None and other.row.settlement_id not in (None, sid)

    detail = client.get(f"{ADMIN}/settlements/{sid}", headers=moderator_headers).json()["data"]
    assert (detail["totalAmount"], detail["commissionAmount"], detail["netAmount"]) == (10_300, 361, 9_939)
    assert (detail["paymentCount"], detail["status"], detail["sellerName"]) == (2, "PENDING", "결제테스트")
    assert [p["id"] for p in detail["payments"]] == [first.id, second.id]

    # 이중 정산 차단: 다시 집계해도 새로 묶일 결제가 없다
    again = client.post(f"{ADMIN}/settlements/aggregate", headers=admin_headers).json()["data"]
    assert again == {"items": [], "total": 0}

    assert _process(client, moderator_headers, sid).status_code == 403
    assert _process(client, admin_headers, sid).json()["data"]["status"] == "COMPLETED"
    assert (first.row.status, second.row.status) == ("SETTLED", "SETTLED") and first.row.settled_at
    assert other.row.status == "CONFIRMED"
    assert _process(client, admin_headers, sid).status_code == 409
    assert _process(client, admin_headers, 10**8).status_code == 404
    assert _audits(db, "PROCESS_SETTLEMENT", sid) == 1

    listed = client.get(f"{ADMIN}/settlements?status=COMPLETED&limit=100", headers=moderator_headers).json()["data"]
    assert sid in [s["id"] for s in listed["items"]] and {s["status"] for s in listed["items"]} == {"COMPLETED"}
    for path in ("/settlements", "/settlements/summary", f"/settlements/{sid}", "/tax-invoices"):
        assert client.get(ADMIN + path, headers=first.seller_h).status_code == 403


def test_settlement_period_uses_korean_dates(client, db, deal, admin_headers):
    d = deal().confirmed()
    d.row.confirmed_at = datetime(2026, 12, 29, 16, 0, tzinfo=timezone.utc)  # KST 12-30 01:00
    db.commit()
    settlement = db.get(Settlement, _settle(client, admin_headers, d))
    assert str(settlement.period_start) == str(settlement.period_end) == "2026-12-30"


# ─── AC-5 세금계산서 ─────────────────────────────────────────────────────────

def test_platform_invoice(client, db, deal, admin_headers, moderator_headers):
    d = deal().confirmed()
    sid = _settle(client, admin_headers, d)
    body = {"issuerType": "PLATFORM_COMMISSION", "settlementId": sid}
    assert _issue(client, admin_headers, **body).status_code == 409  # 지급 전
    _process(client, admin_headers, sid)
    assert _issue(client, moderator_headers, **body).status_code == 403
    assert _issue(client, admin_headers, **body).status_code == 409  # 개인 판매자
    register_account(client, d.seller_h, **BUSINESS)

    def settlement():
        return client.get(f"{ADMIN}/settlements/{sid}", headers=moderator_headers).json()["data"]

    with patch.object(SandboxTaxInvoiceProvider, "issue", side_effect=TaxInvoiceProviderError("장애")):
        failed = _issue(client, admin_headers, **body).json()["data"]
    assert (failed["status"], failed["providerMessage"], failed["ntsConfirmNum"]) == ("FAILED", "장애", None)
    assert (settlement()["platformInvoiceStatus"], settlement()["platformInvoiceNum"]) == ("FAILED", None)

    data = _issue(client, admin_headers, **body).json()["data"]
    assert (data["totalAmount"], data["supplyAmount"], data["vatAmount"]) == (350, 318, 32)
    assert (data["issuerUserId"], data["recipientUserId"]) == (None, d.seller.id)
    assert len(data["ntsConfirmNum"]) == 24 and data["ntsConfirmNum"].isdigit()
    assert _audits(db, "ISSUE_TAX_INVOICE", data["id"]) == 1

    assert _issue(client, admin_headers, **body).status_code == 409
    with patch.object(tax, "_has_active_invoice", return_value=False):  # 동시 발행 → 유니크 인덱스
        assert _issue(client, admin_headers, **body).status_code == 409
    assert db.query(TaxInvoice).filter_by(settlement_id=sid, status="ISSUED").count() == 1

    listed = client.get(f"{ADMIN}/tax-invoices", headers=moderator_headers).json()["data"]["items"]
    assert data["id"] in [i["id"] for i in listed]
    detail = settlement()
    assert (detail["platformInvoiceStatus"], detail["platformInvoiceNum"]) == ("ISSUED", data["ntsConfirmNum"])
    assert detail["sellerBusinessType"] == "INDIVIDUAL_BUSINESS"
    mine = client.get(f"{PAY}/tax-invoices/mine", headers=d.seller_h).json()["data"]
    assert [i["id"] for i in mine] == [data["id"]]  # 실패한 요청은 판매자에게 보이지 않는다


def test_seller_direct_invoices_for_two_buyers(client, db, deal, admin_headers):
    """한 정산에 구매자가 여럿이어도 결제마다 한 장씩, 플랫폼 계산서와도 함께 발행된다."""
    a = deal(price=11_000).confirmed()
    b = deal(price=5_500, seller=(a.seller, a.seller_h)).confirmed()
    sid = _settle(client, admin_headers, a)
    body = {"issuerType": "SELLER_DIRECT", "paymentId": a.id}
    assert _issue(client, admin_headers, **body).status_code == 409  # SETTLED 전
    _process(client, admin_headers, sid)

    for d, amounts in ((a, (11_000, 10_000, 1_000)), (b, (5_500, 5_000, 500))):
        data = _issue(client, admin_headers, issuerType="SELLER_DIRECT", paymentId=d.id).json()["data"]
        assert (data["totalAmount"], data["supplyAmount"], data["vatAmount"]) == amounts
        assert (data["issuerUserId"], data["recipientUserId"]) == (d.seller.id, d.buyer.id)
        assert data["settlementId"] == sid
    register_account(client, a.seller_h, **BUSINESS)
    assert _issue(client, admin_headers, issuerType="PLATFORM_COMMISSION", settlementId=sid).status_code == 200

    assert _issue(client, admin_headers, **body).status_code == 409
    with patch.object(tax, "_has_active_invoice", return_value=False):
        assert _issue(client, admin_headers, **body).status_code == 409
    assert db.query(TaxInvoice).filter_by(payment_id=a.id).count() == 1

    def mine(headers):
        return client.get(f"{PAY}/tax-invoices/mine", headers=headers).json()["data"]

    assert len(mine(a.seller_h)) == 3
    assert [i["paymentId"] for i in mine(a.buyer_h)] == [a.id]
    assert [i["paymentId"] for i in mine(b.buyer_h)] == [b.id]


def test_invoice_target_xor_and_zero_amount(client, deal, admin_headers):
    for body in (
        {"issuerType": "PLATFORM_COMMISSION"}, {"issuerType": "SELLER_DIRECT"},
        {"issuerType": "PLATFORM_COMMISSION", "settlementId": 1, "paymentId": 1},
        {"issuerType": "SELLER_DIRECT", "settlementId": 1, "paymentId": 1},
        {"issuerType": "PLATFORM_COMMISSION", "paymentId": 1}, {"issuerType": "SELLER_DIRECT", "settlementId": 1},
    ):
        assert _issue(client, admin_headers, **body).status_code == 400, body
    assert _issue(client, admin_headers, issuerType="SELLER_DIRECT", paymentId=10**8).status_code == 404

    client.put(f"{ADMIN}/commission/settings", headers=admin_headers, json={"rate": 0})
    d = deal().confirmed()
    sid = _settle(client, admin_headers, d)
    _process(client, admin_headers, sid)
    assert _issue(client, admin_headers, issuerType="PLATFORM_COMMISSION", settlementId=sid).status_code == 400


# ─── PG 어댑터 경계 ──────────────────────────────────────────────────────────

class _Response:
    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


def test_sandbox_never_calls_network_and_production_fails_closed():
    toss = TossPaymentsProvider()
    order = {"payment_key": "pk", "order_id": "o", "amount": 100}
    with patch("app.services.pg_provider.httpx.post") as post:
        toss.confirm(**order)
        toss.cancel(payment_key="pk", reason="r")
        for mode in ("production", "typo"):
            with patch.object(settings, "PG_MODE", mode), patch.object(settings, "TOSS_SECRET_KEY", None):
                with pytest.raises(PGProviderError):
                    toss.confirm(**order)
        post.assert_not_called()

        with patch.object(settings, "PG_MODE", "production"), patch.object(settings, "TOSS_SECRET_KEY", "sk"):
            post.return_value = _Response({"status": "DONE", "totalAmount": 100})
            toss.confirm(**order)
            post.return_value = _Response({"status": "DONE", "totalAmount": 99})
            with pytest.raises(PGProviderError):
                toss.confirm(**order)
            post.return_value = _Response({"status": "CANCELED"})
            toss.cancel(payment_key="a/b", reason="r")
            assert post.call_args.args[0].endswith("/a%2Fb/cancel")


def test_get_payment_adapter():
    toss = TossPaymentsProvider()
    with patch("app.services.pg_provider.httpx.get") as get:
        assert toss.get_payment(payment_key="pk") is None  # sandbox
        get.assert_not_called()

        with patch.object(settings, "PG_MODE", "production"), patch.object(settings, "TOSS_SECRET_KEY", "sk"):
            get.return_value = _Response({"status": "DONE"})
            assert toss.get_payment(payment_key="a/b") == {"status": "DONE"}
            get.assert_called_once_with(
                "https://api.tosspayments.com/v1/payments/a%2Fb", auth=("sk", ""), timeout=30,
            )
            get.return_value = _Response(["not a dict"])
            with pytest.raises(PGProviderError):
                toss.get_payment(payment_key="pk")
            for error in (httpx.ConnectTimeout("timeout"), ValueError("bad json")):
                get.side_effect = error
                with pytest.raises(PGProviderError):
                    toss.get_payment(payment_key="pk")
