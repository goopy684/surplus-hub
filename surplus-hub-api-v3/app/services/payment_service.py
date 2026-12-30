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

from app.core.config import settings
from app.core.permissions import check_permission
from app.models import payment as m
from app.models.admin import AdminAuditLog
from app.models.payment import CommissionSetting, Payment, Settlement, TaxInvoice
from app.models.transaction import Transaction
from app.models.user import User
from app.services.pg_provider import PGProviderError, pg_provider
from app.services.tax_invoice_provider import TaxInvoiceProviderError, get_tax_invoice_provider

logger = logging.getLogger(__name__)

KST = timezone(timedelta(hours=9))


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


def _pg_cancel(db: Session, payment: Payment, reason: str) -> None:
    try:
        pg_provider.cancel(payment_key=payment.pg_payment_key, reason=reason)
    except PGProviderError as e:
        db.rollback()
        raise HTTPException(status_code=502, detail=str(e))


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

def _has_active_payment(db: Session, transaction_id: int) -> bool:
    return db.query(Payment.id).filter(
        Payment.transaction_id == transaction_id, Payment.status.in_(m.ACTIVE_STATUSES),
    ).first() is not None


def prepare_payment(db: Session, buyer: User, transaction_id: int, amount: int) -> Payment:
    tx = _lock_or_404(db, Transaction, Transaction.id == transaction_id)
    if tx.buyer_id != buyer.id:
        raise HTTPException(status_code=403, detail="구매자만 결제할 수 있습니다")
    if tx.status in ("CANCELLED", "COMPLETED"):
        raise HTTPException(status_code=409, detail="취소되었거나 완료된 거래는 결제할 수 없습니다")
    if tx.price <= 0:
        raise HTTPException(status_code=400, detail="무료나눔 거래는 결제 대상이 아닙니다")
    if amount != tx.price:
        raise HTTPException(status_code=400, detail="결제 금액이 거래 금액과 다릅니다")
    if _has_active_payment(db, tx.id):
        raise HTTPException(status_code=409, detail="이미 진행 중인 결제가 있습니다")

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


def _hold_escrow(payment: Payment, payment_key: str) -> None:
    payment.status = m.ESCROW_HELD
    payment.pg_payment_key = payment_key
    payment.paid_at = _now()


def confirm_payment(db: Session, buyer: User, order_id: str, payment_key: str, amount: int) -> Payment:
    payment = _lock_or_404(db, Payment, Payment.order_id == order_id)
    _require_owner(payment, buyer, payment.buyer_id, admin_ok=False)
    if amount != payment.amount:
        raise HTTPException(status_code=400, detail="결제 금액이 주문과 다릅니다")
    if payment.status == m.ESCROW_HELD and payment.pg_payment_key == payment_key:
        return payment  # 재시도 또는 웹훅 선도착
    _require_status(payment, m.PENDING)
    try:
        pg_provider.confirm(payment_key=payment_key, order_id=order_id, amount=payment.amount)
    except PGProviderError as e:
        db.rollback()
        raise HTTPException(status_code=502, detail=str(e))
    _hold_escrow(payment, payment_key)
    db.commit()
    return payment


def _close(payment: Payment, status: str) -> None:
    payment.status = status
    payment.cancelled_at = _now()


def cancel_payment(db: Session, actor: User, ip: Optional[str], order_id: str, reason: str) -> Payment:
    payment = _lock_or_404(db, Payment, Payment.order_id == order_id)
    by_admin = _require_owner(payment, actor, payment.buyer_id)
    _require_status(payment, m.PENDING, m.ESCROW_HELD)
    before = payment.status
    if before == m.ESCROW_HELD:
        _pg_cancel(db, payment, reason)
    _close(payment, m.REFUNDED if before == m.ESCROW_HELD else m.CANCELLED)
    if by_admin:
        _audit(db, actor, ip, "CANCEL_PAYMENT", "payment", payment.id,
               {"from": before, "to": payment.status, "reason": reason})
    db.commit()
    return payment


def _webhook_payment_key(event: dict) -> str:
    payment_key = event.get("paymentKey")
    if not isinstance(payment_key, str) or not 0 < len(payment_key) <= 200:
        raise HTTPException(status_code=400, detail="paymentKey가 필요합니다")
    return payment_key


def handle_toss_webhook(db: Session, payload: dict) -> Optional[Payment]:
    """서명 검증을 통과한 웹훅 처리. 역행·지연·중복 이벤트는 상태를 바꾸지 않는다.

    운영에서는 본문을 믿지 않고 토스 단건 조회 결과의 상태·금액만 쓴다.
    """
    nested = payload.get("data")
    event: dict[str, Any] = nested if isinstance(nested, dict) else payload
    order_id = event.get("orderId")
    if not isinstance(order_id, str):
        raise HTTPException(status_code=400, detail="orderId가 필요합니다")
    payment = _lock_or_404(db, Payment, Payment.order_id == order_id)

    status, amount = event.get("status"), event.get("totalAmount", event.get("amount"))
    if settings.PG_MODE == "production":
        try:
            remote = pg_provider.get_payment(payment_key=_webhook_payment_key(event)) or {}
        except PGProviderError as e:
            db.rollback()
            raise HTTPException(status_code=502, detail=str(e))
        if remote.get("orderId") != payment.order_id:
            raise HTTPException(status_code=400, detail="PG 결제의 주문번호가 일치하지 않습니다")
        status, amount = remote.get("status"), remote.get("totalAmount")

    if status == "DONE":
        if amount != payment.amount:
            raise HTTPException(status_code=400, detail="결제 금액이 주문과 다릅니다")
        if payment.status == m.PENDING:
            _hold_escrow(payment, _webhook_payment_key(event))
        elif payment.status in (m.CANCELLED, m.REFUNDED):
            # 돈은 승인됐는데 우리 쪽은 닫힌 결제 — 자동 처리하지 않고 사람이 확인하게 남긴다
            logger.warning("toss webhook DONE ignored: payment %s is %s", payment.id, payment.status)
    elif status == "CANCELED":
        if payment.status == m.PENDING:
            _close(payment, m.CANCELLED)
        elif payment.status == m.ESCROW_HELD:
            _close(payment, m.REFUNDED)
        elif payment.status not in (m.CANCELLED, m.REFUNDED):
            logger.warning("toss webhook CANCELED ignored: payment %s is %s", payment.id, payment.status)
    db.commit()
    return payment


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
    return payment


def confirm_purchase(db: Session, actor: User, ip: Optional[str], payment_id: int) -> Payment:
    payment = _lock_or_404(db, Payment, Payment.id == payment_id)
    by_admin = _require_owner(payment, actor, payment.buyer_id)
    _require_status(payment, m.DELIVERED)
    _confirm_purchase(payment, _now())
    if by_admin:
        _audit(db, actor, ip, "CONFIRM_PURCHASE", "payment", payment.id, {})
    db.commit()
    return payment


def open_dispute(db: Session, actor: User, payment_id: int, reason: str) -> Payment:
    payment = _lock_or_404(db, Payment, Payment.id == payment_id)
    if actor.id not in (payment.buyer_id, payment.seller_id):
        raise HTTPException(status_code=403, detail="거래 당사자만 분쟁을 신청할 수 있습니다")
    _require_status(payment, m.ESCROW_HELD, m.DELIVERED)
    payment.status = m.DISPUTED
    payment.dispute_reason = reason
    db.commit()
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
    return ids


# ─── 정산 ────────────────────────────────────────────────────────────────────

def aggregate_settlements(db: Session, admin: User, ip: Optional[str]) -> list[Settlement]:
    """구매확정됐고 아직 정산에 묶이지 않은 결제를 판매자별 정산으로 만든다."""
    payments = db.execute(_locked(
        Payment, Payment.status == m.CONFIRMED, Payment.settlement_id.is_(None),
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


def process_settlement(db: Session, admin: User, ip: Optional[str], settlement_id: int) -> Settlement:
    settlement = _lock_or_404(db, Settlement, Settlement.id == settlement_id)
    if settlement.status != m.PENDING:
        raise HTTPException(status_code=409, detail="이미 지급 처리된 정산입니다")
    now = _now()
    for payment in db.execute(_locked(Payment, Payment.settlement_id == settlement.id)).scalars():
        _require_status(payment, m.CONFIRMED)
        payment.status = m.SETTLED
        payment.settled_at = now
    settlement.status = m.COMPLETED
    settlement.processed_by = admin.id
    settlement.processed_at = now
    _audit(db, admin, ip, "PROCESS_SETTLEMENT", "settlement", settlement.id,
           {"sellerId": settlement.seller_id, "netAmount": settlement.net_amount})
    db.commit()
    return settlement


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
