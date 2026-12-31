"""에스크로 결제 상태 머신 · 자동 구매확정 · 정산 · 세금계산서.

모든 전이는 대상 행을 잠근 뒤 검사하고, 외부 어댑터가 성공한 다음에만
상태·감사 로그를 한 트랜잭션으로 커밋한다.
"""

import json
import logging
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Optional

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.banks import bank_name
from app.core.cache import invalidate_material_caches
from app.core.config import settings
from app.core.crypto import CryptoConfigError, decrypt_pii, encrypt_pii
from app.core.notify import notify
from app.core.permissions import check_permission
from app.crud.crud_transaction import crud_transaction
from app.models import payment as m
from app.models.admin import AdminAuditLog
from app.models.payment import CommissionSetting, Payment, SellerPayoutAccount, Settlement, TaxInvoice
from app.models.transaction import Transaction
from app.models.user import User
from app.services.business_registry import BusinessLookupError, verify_business_number
from app.services.payout_provider import (
    PayoutProviderError, PayoutRequest, PayoutResult, PayoutResultUnknown, SellerProfile, get_payout_provider,
)
from app.services.pg_provider import (
    DONE, WAITING_FOR_DEPOSIT, PGApproval, PGProviderError, RefundAccount, parse_approval, pg_provider,
)
from app.services.tax_invoice_provider import TaxInvoiceProviderError, get_tax_invoice_provider
from app.services.toss_payouts import payout_result

logger = logging.getLogger(__name__)

KST = timezone(timedelta(hours=9))
# 지급 요청의 응답을 받지 못했을 때, 이 시간이 지나도 지급대행에 없으면 접수되지 않은 것으로 본다
PAYOUT_NOT_FOUND_AFTER = timedelta(minutes=30)


# ─── 공통 ────────────────────────────────────────────────────────────────────

def _now() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(value: datetime) -> datetime:
    """SQLite는 tz를 버린 naive 값을 돌려준다. 저장은 항상 UTC이므로 naive = UTC로 본다."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def round_half_up(value: Decimal) -> int:
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def calculate_commission(amount: int, rate: Decimal, min_amount: int) -> int:
    """수수료(원) = min(결제금액, max(최소 수수료, 반올림(금액 × 율%)))"""
    return min(amount, max(min_amount, round_half_up(Decimal(amount) * Decimal(rate) / 100)))


def is_admin(user: User, min_role: str = "ADMIN") -> bool:
    return bool(user.is_superuser) or check_permission(user.admin_role, min_role)


def _locked(model, *where):
    # populate_existing: 세션에 이미 읽어 둔 객체가 있어도 잠금 시점 값으로 다시 채운다
    return (
        select(model).where(*where).order_by(model.id)
        .with_for_update().execution_options(populate_existing=True)
    )


def _lock_or_404(db: Session, model, *where):
    obj = db.execute(_locked(model, *where)).scalar_one_or_none()
    if obj is None:
        raise HTTPException(status_code=404, detail="대상을 찾을 수 없습니다")
    return obj


def _audit(db: Session, admin: User, ip: Optional[str], action: str, target_type: str,
           target_id: Optional[int], details: dict) -> None:
    """커밋하지 않는다 — 상태 변경과 같은 트랜잭션에 묶는다."""
    db.add(AdminAuditLog(
        admin_id=admin.id, action=action, target_type=target_type, target_id=target_id,
        details=json.dumps(details, ensure_ascii=False, default=str), ip_address=ip,
    ))


def _require_owner(payment: Payment, actor: User, owner_id: int, *, admin_ok: bool = True) -> bool:
    """당사자면 False, 관리자가 대신 호출한 것이면 True(감사 로그 대상). 둘 다 아니면 403."""
    if actor.id == owner_id:
        return False
    if admin_ok and is_admin(actor):
        return True
    raise HTTPException(status_code=403, detail="이 결제를 처리할 권한이 없습니다")


def _require_status(payment: Payment, *allowed: str) -> None:
    if payment.status not in allowed:
        raise HTTPException(status_code=409, detail=f"현재 상태({payment.status})에서는 처리할 수 없습니다")


def _refund_account(payment: Payment) -> Optional[RefundAccount]:
    """입금된 가상계좌 환불에만 필요하다. 구매자가 아직 등록하지 않았으면 409."""
    if payment.method != m.VIRTUAL_ACCOUNT or payment.status == m.WAITING_DEPOSIT:
        return None
    if not payment.refund_account_enc:
        raise HTTPException(status_code=409, detail="구매자의 환불 계좌를 먼저 등록해야 합니다")
    return RefundAccount(
        bank_code=payment.refund_bank_code, account_number=_decrypt(payment.refund_account_enc),
        holder_name=payment.refund_holder_name,
    )


def _require_same_pg(payment: Payment) -> None:
    """시험 결제에 실제 돈을 보내거나, 실제 결제를 돈이 움직이지 않는 환경에서 끝난 것으로 적지 않는다."""
    if payment.pg_provider != pg_provider.name:
        raise HTTPException(status_code=409, detail=(
            f"결제 #{payment.id}은 지금 설정과 다른 환경({payment.pg_provider})에서 승인되었습니다. "
            "PG_MODE와 토스 키를 확인해 주세요"
        ))


def _require_settlement_pg(db: Session, settlement_id: int) -> None:
    # 정산은 같은 환경의 결제만 묶으므로 하나만 본다
    payment = db.query(Payment).filter(Payment.settlement_id == settlement_id).order_by(Payment.id).first()
    if payment is not None:
        _require_same_pg(payment)


def _pg_cancel(db: Session, payment: Payment, reason: str) -> None:
    _require_same_pg(payment)
    refund_account = _refund_account(payment)
    try:
        pg_provider.cancel(payment_key=payment.pg_payment_key, reason=reason, refund_account=refund_account)
    except PGProviderError as e:
        db.rollback()
        raise HTTPException(status_code=502, detail=str(e))


def _encrypt(value: str) -> str:
    try:
        return encrypt_pii(value)
    except CryptoConfigError as e:
        logger.error("계좌번호를 암호화할 수 없습니다: %s", e)
        raise HTTPException(status_code=503, detail="지금은 계좌를 저장할 수 없습니다")


def _decrypt(token: str) -> str:
    try:
        return decrypt_pii(token)
    except CryptoConfigError as e:
        logger.error("계좌번호를 복호화할 수 없습니다: %s", e)
        raise HTTPException(status_code=503, detail="지금은 계좌를 읽을 수 없습니다")


# ─── 커밋 뒤에 하는 일 (실패해도 결제 상태는 바뀌지 않는다) ──────────────────

def _notify(db: Session, payment: Payment, user_id: int, title: str, body: str) -> None:
    notify(db, user_id=user_id, type="TRANSACTION", title=title, body=body,
           reference_type="payment", reference_id=payment.id)


def _after_held(db: Session, payment: Payment) -> None:
    _notify(db, payment, payment.seller_id, "결제가 완료되었어요",
            f"구매자가 {payment.amount:,}원을 결제했습니다. 자재를 전달한 뒤 '전달 완료'를 눌러 주세요.")


def _after_purchase_confirmed(db: Session, payment: Payment) -> None:
    """구매확정된 거래를 완료 처리해 재고를 차감한다. 재고 문제로 실패해도 구매확정은 유효하다."""
    tx = db.get(Transaction, payment.transaction_id)
    if tx is not None and tx.status == "CONFIRMED":
        try:
            crud_transaction.complete_transaction(db, db_obj=tx)
            invalidate_material_caches()
        except ValueError as e:
            db.rollback()
            logger.warning("payment %s confirmed but transaction %s not completed: %s", payment.id, tx.id, e)
    _notify(db, payment, payment.seller_id, "구매가 확정되었어요",
            f"{payment.amount - payment.commission_amount:,}원이 다음 정산에 포함됩니다.")


def _after_refunded(db: Session, payment: Payment, *, to_seller: str) -> None:
    """환불된 거래를 취소하고 예약된 매물을 다시 판매중으로 돌린다."""
    crud_transaction.cancel_refunded(db, transaction_id=payment.transaction_id)
    invalidate_material_caches()
    _notify(db, payment, payment.buyer_id, "환불이 접수되었어요", f"{payment.amount:,}원을 환불합니다.")
    _notify(db, payment, payment.seller_id, "거래가 환불되었어요", to_seller)


# ─── 수수료 설정 ─────────────────────────────────────────────────────────────

def get_commission_setting(db: Session) -> CommissionSetting:
    """현재 적용 중인 설정. 저장된 행이 없으면 기본값(미저장 객체)."""
    current = db.execute(
        select(CommissionSetting).where(CommissionSetting.effective_from <= _now())
        .order_by(CommissionSetting.effective_from.desc(), CommissionSetting.id.desc()).limit(1)
    ).scalar_one_or_none()
    return current or CommissionSetting(
        rate=Decimal("3.50"), min_amount=0, settlement_cycle="WEEKLY_THU",
        direct_auto_confirm_days=3, delivery_auto_confirm_days=7,
        tax_invoice_mode=m.PLATFORM_COMMISSION,
    )


def update_commission_setting(db: Session, admin: User, ip: Optional[str], changes: dict) -> CommissionSetting:
    """새 행을 쌓는다. 기존 결제의 수수료 스냅샷은 건드리지 않는다."""
    fields = ("rate", "min_amount", "settlement_cycle", "direct_auto_confirm_days",
              "delivery_auto_confirm_days", "tax_invoice_mode")
    current = get_commission_setting(db)
    before = {f: getattr(current, f) for f in fields}
    setting = CommissionSetting(**{**before, **changes}, effective_from=_now(), created_by=admin.id)
    db.add(setting)
    db.flush()
    _audit(db, admin, ip, "UPDATE_COMMISSION_SETTING", "commission_setting", setting.id,
           {"before": before, "after": {f: getattr(setting, f) for f in fields}})
    db.commit()
    return setting


# ─── 결제 ────────────────────────────────────────────────────────────────────

def _active_payment(db: Session, transaction_id: int) -> Optional[Payment]:
    return db.query(Payment).filter(
        Payment.transaction_id == transaction_id, Payment.status.in_(m.ACTIVE_STATUSES),
    ).first()


def prepare_payment(db: Session, buyer: User, transaction_id: int, amount: int) -> Payment:
    tx = _lock_or_404(db, Transaction, Transaction.id == transaction_id)
    if tx.buyer_id != buyer.id:
        raise HTTPException(status_code=403, detail="구매자만 결제할 수 있습니다")
    if tx.status in ("CANCELLED", "COMPLETED"):
        raise HTTPException(status_code=409, detail="취소되었거나 완료된 거래는 결제할 수 없습니다")
    if tx.status != "CONFIRMED":
        raise HTTPException(status_code=409, detail="판매자가 거래를 확인한 뒤에 결제할 수 있습니다")
    if tx.price <= 0:
        raise HTTPException(status_code=400, detail="무료나눔 거래는 결제 대상이 아닙니다")
    if amount != tx.price:
        raise HTTPException(status_code=400, detail="결제 금액이 거래 금액과 다릅니다")
    if not settings.accepts_payment(tx.seller_id, tx.price):
        raise HTTPException(status_code=409, detail="아직 안전결제를 쓸 수 없는 거래입니다")
    active = _active_payment(db, tx.id)
    if active is not None:
        if active.status == m.PENDING:
            return active  # 결제창을 닫았다가 다시 연 경우. 같은 주문번호로 이어서 결제한다
        raise HTTPException(status_code=409, detail="이미 진행 중인 결제가 있습니다")
    # 판매자 정보를 결제 전에 보여줄 의무가 있고(전자상거래법 제20조), 계좌가 없으면 대금을 보낼 수 없다
    if _seller_account(db, tx.seller_id) is None:
        raise HTTPException(status_code=409, detail="판매자가 정산 정보를 등록한 뒤에 결제할 수 있습니다")

    setting = get_commission_setting(db)
    payment = Payment(
        transaction_id=tx.id, buyer_id=tx.buyer_id, seller_id=tx.seller_id,
        order_id=f"SH-{tx.id}-{uuid.uuid4().hex}", amount=tx.price,
        commission_rate=setting.rate,
        commission_amount=calculate_commission(tx.price, setting.rate, setting.min_amount),
        pg_provider=pg_provider.name, status=m.PENDING,
    )
    db.add(payment)
    try:
        db.commit()
    except IntegrityError:  # 동시 요청: uq_payments_active_transaction
        db.rollback()
        raise HTTPException(status_code=409, detail="이미 진행 중인 결제가 있습니다")
    return payment


def _apply_approval(payment: Payment, payment_key: str, approval: PGApproval) -> None:
    """승인 결과를 반영한다. 가상계좌는 입금 전이면 WAITING_DEPOSIT, 돈이 들어왔으면 ESCROW_HELD."""
    payment.pg_payment_key, payment.pg_provider = payment_key, pg_provider.name
    payment.method = approval.method
    if approval.virtual_account:
        payment.virtual_bank_code = approval.virtual_account.bank_code
        payment.virtual_account_number = approval.virtual_account.account_number
        payment.deposit_due_at = approval.virtual_account.due_at
    if approval.status == WAITING_FOR_DEPOSIT:
        payment.status = m.WAITING_DEPOSIT
        payment.paid_at = None
    else:
        _hold_escrow(payment)


def _hold_escrow(payment: Payment) -> None:
    payment.status = m.ESCROW_HELD
    payment.paid_at = _now()


def confirm_payment(db: Session, buyer: User, order_id: str, payment_key: str, amount: int) -> Payment:
    payment = _lock_or_404(db, Payment, Payment.order_id == order_id)
    _require_owner(payment, buyer, payment.buyer_id, admin_ok=False)
    if amount != payment.amount:
        raise HTTPException(status_code=400, detail="결제 금액이 주문과 다릅니다")
    if payment.status in (m.ESCROW_HELD, m.WAITING_DEPOSIT) and payment.pg_payment_key == payment_key:
        return payment  # 재시도 또는 웹훅 선도착
    _require_status(payment, m.PENDING)
    # 결제창이 열려 있는 동안 거래가 취소·완료됐으면 승인하지 않는다. 승인 전이라 돈은 빠져나가지 않는다
    if _lock_or_404(db, Transaction, Transaction.id == payment.transaction_id).status != "CONFIRMED":
        raise HTTPException(status_code=409, detail="취소되었거나 완료된 거래는 결제할 수 없습니다")
    try:
        approval = pg_provider.confirm(payment_key=payment_key, order_id=order_id, amount=payment.amount)
    except PGProviderError as e:
        db.rollback()
        raise HTTPException(status_code=502, detail=str(e))
    _apply_approval(payment, payment_key, approval)
    db.commit()
    if payment.status == m.ESCROW_HELD:
        _after_held(db, payment)
    return payment


def simulate_deposit(db: Session, buyer: User, payment_id: int) -> Payment:
    """sandbox 전용: 가상계좌에 입금된 것으로 처리한다. 운영에서는 웹훅이 이 일을 한다."""
    if settings.PG_MODE != "sandbox":
        raise HTTPException(status_code=404, detail="Not Found")
    payment = _lock_or_404(db, Payment, Payment.id == payment_id)
    _require_owner(payment, buyer, payment.buyer_id, admin_ok=False)
    _require_status(payment, m.WAITING_DEPOSIT)
    _hold_escrow(payment)
    db.commit()
    _after_held(db, payment)
    return payment


def set_refund_account(db: Session, buyer: User, payment_id: int, bank_code: str, account_number: str,
                       holder_name: str) -> Payment:
    payment = _lock_or_404(db, Payment, Payment.id == payment_id)
    _require_owner(payment, buyer, payment.buyer_id, admin_ok=False)
    if payment.method != m.VIRTUAL_ACCOUNT:
        raise HTTPException(status_code=400, detail="가상계좌로 결제한 거래만 환불 계좌가 필요합니다")
    _require_status(payment, m.ESCROW_HELD, m.DELIVERED, m.DISPUTED)
    payment.refund_bank_code = bank_code
    payment.refund_account_enc = _encrypt(account_number)
    payment.refund_holder_name = holder_name
    db.commit()
    return payment


def _close(payment: Payment, status: str) -> None:
    payment.status = status
    payment.cancelled_at = _now()


def cancel_payment(db: Session, actor: User, ip: Optional[str], order_id: str, reason: str) -> Payment:
    payment = _lock_or_404(db, Payment, Payment.order_id == order_id)
    by_admin = _require_owner(payment, actor, payment.buyer_id)
    _require_status(payment, m.PENDING, m.WAITING_DEPOSIT, m.ESCROW_HELD)
    before = payment.status
    if before != m.PENDING:
        _pg_cancel(db, payment, reason)
    _close(payment, m.REFUNDED if before == m.ESCROW_HELD else m.CANCELLED)
    if by_admin:
        _audit(db, actor, ip, "CANCEL_PAYMENT", "payment", payment.id,
               {"from": before, "to": payment.status, "reason": reason})
    db.commit()
    if payment.status == m.REFUNDED:
        _after_refunded(db, payment, to_seller="전달 전에 결제가 취소되어 거래를 취소했습니다.")
    return payment


def _webhook_payment_key(event: dict, payment: Payment) -> str:
    # 가상계좌 입금 이벤트(DEPOSIT_CALLBACK)에는 paymentKey가 없다. 승인 때 저장한 값을 쓴다
    payment_key = payment.pg_payment_key or event.get("paymentKey")
    if not isinstance(payment_key, str) or not 0 < len(payment_key) <= 200:
        raise HTTPException(status_code=400, detail="paymentKey가 필요합니다")
    return payment_key


def handle_toss_webhook(db: Session, payload: dict) -> Optional[Payment]:
    """서명 검증을 통과한 웹훅 처리. 역행·지연·중복 이벤트는 상태를 바꾸지 않는다.

    운영에서는 본문을 믿지 않고 토스 단건 조회 결과의 상태·금액만 쓴다.
    결제가 아닌 이벤트(지급·셀러)는 None을 돌려준다.
    """
    event_type = payload.get("eventType")
    if event_type == "payout.changed":
        _handle_payout_event(db, payload.get("entityBody"))
        return None
    if event_type == "seller.changed":
        _handle_seller_event(db, payload.get("entityBody"))
        return None

    nested = payload.get("data")
    event: dict[str, Any] = nested if isinstance(nested, dict) else payload
    order_id = event.get("orderId")
    if not isinstance(order_id, str):
        raise HTTPException(status_code=400, detail="orderId가 필요합니다")
    payment = _lock_or_404(db, Payment, Payment.order_id == order_id)

    if settings.PG_MODE == "production":
        try:
            remote = pg_provider.get_payment(payment_key=_webhook_payment_key(event, payment)) or {}
        except PGProviderError as e:
            db.rollback()
            raise HTTPException(status_code=502, detail=str(e))
        if remote.get("orderId") != payment.order_id:
            raise HTTPException(status_code=400, detail="PG 결제의 주문번호가 일치하지 않습니다")
        event = {**remote, "paymentKey": event.get("paymentKey")}

    before = payment.status
    _apply_webhook_status(payment, event)
    db.commit()
    if payment.status == before:
        return payment
    if payment.status == m.ESCROW_HELD:
        _after_held(db, payment)
    elif payment.status == m.REFUNDED:
        _after_refunded(db, payment, to_seller="결제가 취소되어 거래를 취소했습니다.")
    return payment


def _apply_webhook_status(payment: Payment, event: dict) -> None:
    status, before = event.get("status"), payment.status
    if status in (DONE, WAITING_FOR_DEPOSIT):
        if event.get("totalAmount", event.get("amount")) != payment.amount and (
            status == DONE or before == m.PENDING
        ):
            raise HTTPException(status_code=400, detail="결제 금액이 주문과 다릅니다")
        # 입금 오류로 은행이 입금을 되돌리면 DONE 뒤에 WAITING_FOR_DEPOSIT이 다시 온다
        reverted = status == WAITING_FOR_DEPOSIT and before == m.ESCROW_HELD and payment.method == m.VIRTUAL_ACCOUNT
        if before == m.PENDING:
            _apply_approval(payment, _webhook_payment_key(event, payment), parse_approval(event))
        elif status == DONE and before == m.WAITING_DEPOSIT:
            _hold_escrow(payment)
        elif reverted:
            logger.warning("toss webhook deposit reverted: payment %s", payment.id)
            payment.status, payment.paid_at = m.WAITING_DEPOSIT, None
        elif status == DONE and before in (m.CANCELLED, m.REFUNDED):
            # 돈은 승인됐는데 우리 쪽은 닫힌 결제 — 자동 처리하지 않고 사람이 확인하게 남긴다
            logger.warning("toss webhook DONE ignored: payment %s is %s", payment.id, before)
        elif status == WAITING_FOR_DEPOSIT and before in (m.DELIVERED, m.DISPUTED, m.CONFIRMED, m.SETTLED):
            logger.error("toss webhook deposit reverted after delivery: payment %s is %s", payment.id, before)
    elif status == "CANCELED":
        if before in (m.PENDING, m.WAITING_DEPOSIT):
            _close(payment, m.CANCELLED)
        elif before == m.ESCROW_HELD:
            _close(payment, m.REFUNDED)
        elif before not in (m.CANCELLED, m.REFUNDED):
            logger.warning("toss webhook CANCELED ignored: payment %s is %s", payment.id, before)
    elif status == "EXPIRED" and before == m.WAITING_DEPOSIT:
        _close(payment, m.CANCELLED)  # 입금 기한이 지났다. 거래는 그대로라 다시 결제할 수 있다


# ─── 에스크로 진행 ───────────────────────────────────────────────────────────

def _confirm_purchase(payment: Payment, now: datetime) -> None:
    payment.status = m.CONFIRMED
    payment.confirmed_at = now


def mark_delivered(db: Session, actor: User, ip: Optional[str], payment_id: int, delivery_type: str) -> Payment:
    payment = _lock_or_404(db, Payment, Payment.id == payment_id)
    by_admin = _require_owner(payment, actor, payment.seller_id)
    _require_status(payment, m.ESCROW_HELD)
    setting = get_commission_setting(db)
    days = setting.direct_auto_confirm_days if delivery_type == "DIRECT" else setting.delivery_auto_confirm_days
    payment.status = m.DELIVERED
    payment.delivery_type = delivery_type
    payment.delivered_at = _now()
    payment.auto_confirm_due_at = payment.delivered_at + timedelta(days=days)
    if by_admin:
        _audit(db, actor, ip, "DELIVER_PAYMENT", "payment", payment.id, {"deliveryType": delivery_type})
    db.commit()
    _notify(db, payment, payment.buyer_id, "자재가 전달되었어요",
            f"확인한 뒤 구매확정을 눌러 주세요. {days}일 안에 문제를 신고하지 않으면 자동으로 확정됩니다.")
    return payment


def confirm_purchase(db: Session, actor: User, ip: Optional[str], payment_id: int) -> Payment:
    payment = _lock_or_404(db, Payment, Payment.id == payment_id)
    by_admin = _require_owner(payment, actor, payment.buyer_id)
    _require_status(payment, m.DELIVERED)
    _confirm_purchase(payment, _now())
    if by_admin:
        _audit(db, actor, ip, "CONFIRM_PURCHASE", "payment", payment.id, {})
    db.commit()
    _after_purchase_confirmed(db, payment)
    return payment


def open_dispute(db: Session, actor: User, payment_id: int, reason: str) -> Payment:
    payment = _lock_or_404(db, Payment, Payment.id == payment_id)
    if actor.id not in (payment.buyer_id, payment.seller_id):
        raise HTTPException(status_code=403, detail="거래 당사자만 분쟁을 신청할 수 있습니다")
    _require_status(payment, m.ESCROW_HELD, m.DELIVERED)
    payment.status = m.DISPUTED
    payment.dispute_reason = reason
    db.commit()
    other_id = payment.seller_id if actor.id == payment.buyer_id else payment.buyer_id
    _notify(db, payment, other_id, "거래에 문제가 신고되었어요",
            "운영팀이 확인할 때까지 대금 지급과 자동 구매확정을 멈춥니다.")
    return payment


def resolve_dispute(db: Session, admin: User, ip: Optional[str], payment_id: int,
                    resolution: str, note: Optional[str]) -> Payment:
    payment = _lock_or_404(db, Payment, Payment.id == payment_id)
    _require_status(payment, m.DISPUTED)
    if resolution == m.REFUNDED:
        _pg_cancel(db, payment, note or "분쟁 환불")
        _close(payment, m.REFUNDED)
    else:
        _confirm_purchase(payment, _now())
    _audit(db, admin, ip, "RESOLVE_DISPUTE", "payment", payment.id, {"resolution": resolution, "note": note})
    db.commit()
    if payment.status == m.REFUNDED:
        _after_refunded(db, payment, to_seller="운영팀 확인 결과 구매자에게 환불했습니다.")
    else:
        _after_purchase_confirmed(db, payment)
        _notify(db, payment, payment.buyer_id, "신고 처리가 끝났어요", "운영팀 확인 결과 구매확정으로 처리했습니다.")
    return payment


def auto_confirm_due_payments(db: Session, now: datetime, *, admin: Optional[User] = None,
                              ip: Optional[str] = None) -> list[int]:
    """기한이 지난 DELIVERED 결제를 구매확정하고 결제 id를 돌려준다. 분쟁 건은 상태가 달라 제외된다."""
    now = as_utc(now)
    rows = db.execute(_locked(
        Payment, Payment.status == m.DELIVERED, Payment.auto_confirm_due_at <= now,
    )).scalars().all()
    due = [p for p in rows if as_utc(p.auto_confirm_due_at) <= now]
    for payment in due:
        _confirm_purchase(payment, now)
    ids = [p.id for p in due]
    if admin is not None:
        _audit(db, admin, ip, "AUTO_CONFIRM_PAYMENTS", "payment", None, {"paymentIds": ids})
    db.commit()
    for payment in due:
        _after_purchase_confirmed(db, payment)
        _notify(db, payment, payment.buyer_id, "구매가 자동으로 확정되었어요", "확인 기한이 지나 구매확정으로 처리했습니다.")
    return ids


# ─── 정산 ────────────────────────────────────────────────────────────────────

def aggregate_settlements(db: Session, admin: User, ip: Optional[str]) -> list[Settlement]:
    """구매확정됐고 아직 정산에 묶이지 않은 결제를 판매자별 정산으로 만든다."""
    payments = db.execute(_locked(
        Payment, Payment.status == m.CONFIRMED, Payment.settlement_id.is_(None),
        Payment.pg_provider == pg_provider.name,
    )).scalars().all()
    by_seller: dict[int, list[Payment]] = defaultdict(list)
    for payment in payments:
        by_seller[payment.seller_id].append(payment)

    settlements = []
    for seller_id, items in by_seller.items():
        days = [as_utc(p.confirmed_at).astimezone(KST).date() for p in items]
        total = sum(p.amount for p in items)
        commission = sum(p.commission_amount for p in items)
        settlement = Settlement(
            seller_id=seller_id, period_start=min(days), period_end=max(days),
            total_amount=total, commission_amount=commission, net_amount=total - commission,
            payment_count=len(items), status=m.PENDING,
        )
        db.add(settlement)
        db.flush()
        for payment in items:
            payment.settlement_id = settlement.id
        settlements.append(settlement)
    _audit(db, admin, ip, "AGGREGATE_SETTLEMENTS", "settlement", None,
           {"settlementIds": [s.id for s in settlements], "paymentCount": len(payments)})
    db.commit()
    return settlements


def _mask_account(last4: str) -> str:
    return f"****{last4}"


def _seller_account(db: Session, seller_id: int) -> Optional[SellerPayoutAccount]:
    return db.query(SellerPayoutAccount).filter(SellerPayoutAccount.user_id == seller_id).first()


def _require_unpaid(settlement: Settlement) -> None:
    if settlement.status not in (m.PENDING, m.FAILED):
        raise HTTPException(status_code=409, detail="이미 지급했거나 지급 중인 정산입니다")


def process_settlement(db: Session, admin: User, ip: Optional[str], settlement_id: int) -> Settlement:
    """판매자에게 지급을 요청한다. 결과가 바로 오지 않으면 PAYING으로 남고 웹훅이 마무리한다."""
    settlement = db.get(Settlement, settlement_id)
    if settlement is None:
        raise HTTPException(status_code=404, detail="대상을 찾을 수 없습니다")
    _require_unpaid(settlement)
    try:
        provider = get_payout_provider()
    except PayoutProviderError as e:
        raise HTTPException(status_code=503, detail=str(e))
    account = _seller_account(db, settlement.seller_id)
    if account is None:
        raise HTTPException(status_code=409, detail="판매자가 정산 계좌를 아직 등록하지 않았습니다")
    if account.provider_status not in m.SELLER_PAYABLE or account.provider_env != pg_provider.name:
        # 등록하지 못했거나 심사 결과 웹훅을 놓쳤을 수 있다. 커밋하므로 정산을 잠그기 전에 끝낸다
        _sync_seller(db, settlement.seller)

    settlement = _lock_or_404(db, Settlement, Settlement.id == settlement_id)
    _require_unpaid(settlement)
    for payment in db.execute(_locked(Payment, Payment.settlement_id == settlement.id)).scalars():
        _require_status(payment, m.CONFIRMED)
        _require_same_pg(payment)
    account = _lock_or_404(db, SellerPayoutAccount, SellerPayoutAccount.user_id == settlement.seller_id)
    _require_payable(account)

    request = PayoutRequest(
        ref=f"ST-{settlement.id}-{uuid.uuid4().hex[:12]}", seller_id=account.provider_seller_id,
        amount=settlement.net_amount,
    )
    settlement.status = m.PAYING
    settlement.payout_ref = request.ref
    settlement.payout_id = None
    settlement.payout_requested_at = _now()
    settlement.payout_failure_reason = None
    settlement.bank_name = bank_name(account.bank_code)
    settlement.account_number = _mask_account(account.account_last4)
    settlement.processed_by = admin.id
    _audit(db, admin, ip, "PROCESS_SETTLEMENT", "settlement", settlement.id,
           {"sellerId": settlement.seller_id, "netAmount": settlement.net_amount, "payoutRef": request.ref})
    # 요청 전에 커밋한다. 응답을 못 받고 죽어도 PAYING으로 남아 같은 돈을 두 번 보내지 않는다
    db.commit()
    try:
        result = provider.request(request)
    except PayoutProviderError as e:
        result = PayoutResult(m.FAILED, reason=str(e))
    except PayoutResultUnknown as e:
        # 접수됐을 수도 있다. 지급 중으로 두고 웹훅이나 sync_payout이 결과를 확인한다
        logger.error("payout result unknown: ref=%s %s", request.ref, e)
        return settlement
    return apply_payout_result(db, request.ref, result) or settlement


def apply_payout_result(db: Session, payout_ref: str, result: PayoutResult) -> Optional[Settlement]:
    """지급 결과를 반영한다. 지난 시도의 결과나 중복 이벤트는 무시한다."""
    settlement = db.execute(_locked(Settlement, Settlement.payout_ref == payout_ref)).scalar_one_or_none()
    if settlement is None or settlement.status != m.PAYING:
        logger.warning("payout result ignored: ref=%s result=%s", payout_ref, result.status)
        db.rollback()
        return settlement
    settlement.payout_id = result.id or settlement.payout_id
    settlement.status = result.status
    if result.status == m.PAYING:
        db.commit()
        return settlement
    if result.status == m.COMPLETED:
        now = _now()
        settlement.processed_at = now
        for payment in db.execute(_locked(Payment, Payment.settlement_id == settlement.id)).scalars():
            payment.status = m.SETTLED
            payment.settled_at = now
    else:
        settlement.payout_failure_reason = (result.reason or "지급에 실패했습니다")[:300]
    db.commit()
    if result.status == m.COMPLETED:
        notify(db, user_id=settlement.seller_id, type="TRANSACTION", title="정산금을 보냈어요",
               body=f"{settlement.net_amount:,}원을 {settlement.bank_name} 계좌로 보냈습니다.",
               reference_type="settlement", reference_id=settlement.id)
    return settlement


def _handle_payout_event(db: Session, payout: Any) -> None:
    if not isinstance(payout, dict) or not isinstance(payout.get("refPayoutId"), str):
        raise HTTPException(status_code=400, detail="refPayoutId가 필요합니다")
    apply_payout_result(db, payout["refPayoutId"], payout_result(payout))


def sync_payout(db: Session, settlement_id: int) -> Settlement:
    """지급 중인 정산의 결과를 지급대행에 물어 반영한다. 웹훅이 오지 않았을 때 쓴다."""
    settlement = db.get(Settlement, settlement_id)
    if settlement is None:
        raise HTTPException(status_code=404, detail="대상을 찾을 수 없습니다")
    if settlement.status != m.PAYING:
        return settlement
    _require_settlement_pg(db, settlement.id)
    ref, requested_at = settlement.payout_ref, as_utc(settlement.payout_requested_at)
    try:
        result = get_payout_provider().lookup(ref, settlement.payout_id)
    except (PayoutProviderError, PayoutResultUnknown) as e:
        raise HTTPException(status_code=502, detail=str(e))
    if result is None:
        # 요청이 아직 처리 중일 수 있어 시간을 두고 판단한다
        if _now() - requested_at < PAYOUT_NOT_FOUND_AFTER:
            return settlement
        result = PayoutResult(m.FAILED, reason="지급대행 목록에 없는 요청입니다. 토스 상점관리자에서 확인한 뒤 다시 지급해 주세요")
    return apply_payout_result(db, ref, result) or settlement


def sync_paying_settlements(db: Session) -> list[int]:
    """지급 중인 정산을 모두 확인하고, 결과가 정해진 정산 id를 돌려준다."""
    ids = db.execute(select(Settlement.id).where(Settlement.status == m.PAYING).order_by(Settlement.id)).scalars().all()
    done = []
    for settlement_id in ids:
        try:
            if sync_payout(db, settlement_id).status != m.PAYING:
                done.append(settlement_id)
        except HTTPException as e:
            logger.error("payout sync failed: settlement=%s %s", settlement_id, e.detail)
        db.rollback()
    return done


# ─── 정산 계좌 ───────────────────────────────────────────────────────────────

def get_payout_account(db: Session, seller: User) -> Optional[SellerPayoutAccount]:
    return _seller_account(db, seller.id)


def get_seller_info(db: Session, buyer: User, transaction_id: int) -> tuple[Optional[SellerPayoutAccount], User]:
    tx = db.get(Transaction, transaction_id)
    if tx is None:
        raise HTTPException(status_code=404, detail="대상을 찾을 수 없습니다")
    if tx.buyer_id != buyer.id:
        raise HTTPException(status_code=403, detail="구매자만 볼 수 있습니다")
    return _seller_account(db, tx.seller_id), tx.seller


def save_payout_account(db: Session, seller: User, values: dict) -> SellerPayoutAccount:
    """values는 PayoutAccountUpdate 필드. 사업자등록번호는 users.business_number에 저장한다."""
    values = dict(values)
    account_number, business_number = values.pop("account_number"), values.pop("business_number")
    if values["business_type"] == m.INDIVIDUAL:
        values["company_name"] = values["representative_name"] = values["business_address"] = None
    else:
        try:
            seller.business_number = verify_business_number(business_number)
        except BusinessLookupError as e:
            raise HTTPException(status_code=503, detail=str(e))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    account = db.execute(
        _locked(SellerPayoutAccount, SellerPayoutAccount.user_id == seller.id)
    ).scalar_one_or_none() or SellerPayoutAccount(user_id=seller.id)
    # 예약한 지급은 며칠 뒤에 나갈 수 있다. 그 사이 계좌를 바꾸면 관리자가 확인한 계좌와 다른 곳으로 돈이 간다
    if db.query(Settlement.id).filter(Settlement.seller_id == seller.id, Settlement.status == m.PAYING).first():
        raise HTTPException(status_code=409, detail="지급 중인 정산금이 있습니다. 지급이 끝난 뒤 계좌를 바꿔 주세요")
    if account.business_type != values["business_type"]:
        account.provider_seller_id = None  # 지급대행은 등록한 판매자의 유형을 바꿀 수 없어 새로 등록한다
    for field, value in values.items():
        setattr(account, field, value)
    account.account_number_enc = _encrypt(account_number)
    account.account_last4 = account_number[-4:]
    account.provider_status = account.provider_error = None  # 지급대행이 받아들일 때까지 지급하지 않는다
    db.add_all([account, seller])
    try:
        db.commit()
    except IntegrityError:  # 같은 사람이 동시에 두 번 등록
        db.rollback()
        raise HTTPException(status_code=409, detail="잠시 뒤 다시 시도해 주세요")
    _sync_seller(db, seller)
    return account


def _sync_seller(db: Session, seller: User) -> None:
    """판매자와 계좌를 지급대행에 등록하거나 고친다. 실패하면 이유를 남기고 지급을 막는다."""
    try:
        provider = get_payout_provider()
    except PayoutProviderError:
        return  # 지급대행을 켜기 전. 첫 지급 때 등록한다
    # 잠그고 읽어, 계좌를 연달아 바꿔도 마지막에 저장한 계좌가 지급대행에 남게 한다
    account = _lock_or_404(db, SellerPayoutAccount, SellerPayoutAccount.user_id == seller.id)
    if account.provider_env != pg_provider.name:  # 시험 환경에 등록한 판매자는 실제 환경에 없다
        account.provider_env, account.provider_seller_id, account.provider_status = pg_provider.name, None, None
    business = account.business_type != m.INDIVIDUAL
    profile = SellerProfile(
        # refSellerId는 7~20자이고 다시 쓸 수 없어 등록할 때마다 새로 만든다
        ref=f"sh{seller.id}-{uuid.uuid4().hex}"[:20], business_type=account.business_type,
        email=seller.email, phone=account.phone, bank_code=account.bank_code,
        account_number=_decrypt(account.account_number_enc), holder_name=account.holder_name,
        company_name=account.company_name if business else None,
        representative_name=account.representative_name if business else None,
        business_number=seller.business_number if business else None,
    )
    try:
        registered = provider.save_seller(profile, account.provider_seller_id)
    except (PayoutProviderError, PayoutResultUnknown) as e:
        logger.error("payout seller sync failed: user=%s %s", seller.id, e)
        account.provider_error = str(e)[:300]
    else:
        account.provider_seller_id, account.provider_status = registered.id, registered.status
        account.provider_error = None
    db.commit()


_SELLER_NOT_PAYABLE = {
    m.SELLER_APPROVAL_REQUIRED: "판매자가 토스페이먼츠 본인인증을 아직 마치지 않았습니다",
    m.SELLER_KYC_REQUIRED: "판매자가 토스페이먼츠 고객확인을 마쳐야 지급할 수 있습니다",
}


def _require_payable(account: SellerPayoutAccount) -> None:
    if account.provider_error:
        raise HTTPException(status_code=409, detail=f"판매자 계좌를 지급대행에 등록하지 못했습니다: {account.provider_error}")
    if account.provider_status not in m.SELLER_PAYABLE:
        raise HTTPException(status_code=409, detail=_SELLER_NOT_PAYABLE.get(
            account.provider_status, "판매자를 지급대행에 아직 등록하지 않았습니다"))


_SELLER_NOTICES = {
    m.SELLER_PARTIALLY_APPROVED: ("정산 계좌 확인이 끝났어요", "이제 판매 대금을 받을 수 있습니다."),
    m.SELLER_APPROVED: ("정산 계좌 확인이 끝났어요", "이제 판매 대금을 받을 수 있습니다."),
    m.SELLER_KYC_REQUIRED: ("고객확인이 필요해요", "토스페이먼츠가 보낸 안내에 따라 고객확인을 마쳐야 정산금을 받을 수 있습니다."),
}


def _handle_seller_event(db: Session, seller: Any) -> None:
    if not isinstance(seller, dict) or not isinstance(seller.get("id"), str):
        raise HTTPException(status_code=400, detail="셀러 id가 필요합니다")
    account = db.execute(
        _locked(SellerPayoutAccount, SellerPayoutAccount.provider_seller_id == seller["id"])
    ).scalar_one_or_none()
    status = seller.get("status")
    # provider_status가 비어 있으면 바꾼 계좌를 아직 보내지 못한 것이다. 보낸 뒤의 응답으로 상태를 정한다
    if (
        account is None or status not in m.SELLER_STATUSES
        or account.provider_status is None or account.provider_status == status
    ):
        db.rollback()
        return
    before, account.provider_status = account.provider_status, status
    user_id = account.user_id
    db.commit()
    # 일부 승인에서 전체 승인으로 바뀐 것은 판매자에게 달라지는 일이 없다
    if status in _SELLER_NOTICES and not (before in m.SELLER_PAYABLE and status in m.SELLER_PAYABLE):
        title, body = _SELLER_NOTICES[status]
        notify(db, user_id=user_id, type="TRANSACTION", title=title, body=body,
               reference_type="settlement", reference_id=user_id)


# ─── 세금계산서 ──────────────────────────────────────────────────────────────

def _has_issued_invoice(db: Session, issuer_type: str, target) -> bool:
    return db.query(TaxInvoice.id).filter(
        TaxInvoice.status == m.ISSUED, TaxInvoice.issuer_type == issuer_type, target,
    ).first() is not None


def issue_tax_invoice(db: Session, admin: User, ip: Optional[str], issuer_type: str,
                      settlement_id: Optional[int], payment_id: Optional[int]) -> TaxInvoice:
    if issuer_type == m.PLATFORM_COMMISSION:
        if settlement_id is None or payment_id is not None:
            raise HTTPException(status_code=400, detail="플랫폼 수수료 계산서는 settlementId만 지정해야 합니다")
        settlement = _lock_or_404(db, Settlement, Settlement.id == settlement_id)
        if settlement.status != m.COMPLETED:
            raise HTTPException(status_code=409, detail="지급 완료된 정산만 발행할 수 있습니다")
        issuer_id, recipient_id, total = None, settlement.seller_id, settlement.commission_amount
        duplicate = TaxInvoice.settlement_id == settlement.id
    else:
        if payment_id is None or settlement_id is not None:
            raise HTTPException(status_code=400, detail="판매자 계산서는 paymentId만 지정해야 합니다")
        payment = _lock_or_404(db, Payment, Payment.id == payment_id)
        if payment.status != m.SETTLED:
            raise HTTPException(status_code=409, detail="정산 완료된 결제만 발행할 수 있습니다")
        settlement_id = payment.settlement_id
        issuer_id, recipient_id, total = payment.seller_id, payment.buyer_id, payment.amount
        duplicate = TaxInvoice.payment_id == payment.id

    if total <= 0:
        raise HTTPException(status_code=400, detail="0원 세금계산서는 발행할 수 없습니다")
    if _has_issued_invoice(db, issuer_type, duplicate):
        raise HTTPException(status_code=409, detail="이미 발행된 세금계산서가 있습니다")

    supply = round_half_up(Decimal(total) / Decimal("1.1"))
    issued_at = _now()
    try:
        provider = get_tax_invoice_provider()
        confirm_num = provider.issue(
            issued_at=issued_at.astimezone(KST), supply_amount=supply,
            vat_amount=total - supply, total_amount=total,
        )
    except TaxInvoiceProviderError as e:
        db.rollback()
        raise HTTPException(status_code=502, detail=str(e))

    invoice = TaxInvoice(
        settlement_id=settlement_id, payment_id=payment_id, issuer_type=issuer_type,
        issuer_user_id=issuer_id, recipient_user_id=recipient_id, supply_amount=supply,
        vat_amount=total - supply, total_amount=total, nts_confirm_num=confirm_num,
        provider=provider.name, status=m.ISSUED, issued_at=issued_at,
    )
    db.add(invoice)
    try:
        db.flush()
    except IntegrityError:  # 동시 요청: uq_tax_invoices_issued_*
        db.rollback()
        raise HTTPException(status_code=409, detail="이미 발행된 세금계산서가 있습니다")
    _audit(db, admin, ip, "ISSUE_TAX_INVOICE", "tax_invoice", invoice.id,
           {"issuerType": issuer_type, "settlementId": settlement_id, "paymentId": payment_id,
            "totalAmount": total, "ntsConfirmNum": confirm_num})
    db.commit()
    return invoice
