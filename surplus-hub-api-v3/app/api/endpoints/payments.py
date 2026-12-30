import json
import os
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.api import deps
from app.core.config import settings
from app.models.payment import Payment, TaxInvoice
from app.models.user import User
from app.schemas.payment import (
    PaymentCancel, PaymentConfirm, PaymentDeliver, PaymentDispute, PaymentOut, PaymentPrepare, TaxInvoiceOut,
)
from app.services import payment_service
from app.services.pg_provider import pg_provider

router = APIRouter()


def _ok(payment: Payment) -> dict:
    return {"status": "success", "data": PaymentOut.model_validate(payment)}


def _page(query, order_by, schema, page: int, limit: int) -> dict:
    total = query.count()
    rows = query.order_by(order_by).offset((page - 1) * limit).limit(limit).all()
    total_pages = (total + limit - 1) // limit
    return {
        "status": "success",
        "data": [schema.model_validate(r) for r in rows],
        "meta": {
            "totalCount": total, "page": page, "limit": limit,
            "hasNextPage": page < total_pages, "totalPages": total_pages,
        },
    }


def _block_sandbox_outside_local() -> None:
    """운영 환경에서 과금 없는 sandbox 결제가 실제 결제처럼 처리되지 않게 막는다.

    Railway가 넣어 주는 변수도 본다. APP_ENV를 빠뜨리면 기본값 local로 배포되기 때문이다.
    """
    on_railway = os.environ.get("RAILWAY_ENVIRONMENT") or os.environ.get("RAILWAY_ENVIRONMENT_NAME")
    if (
        (on_railway or settings.APP_ENV.lower() not in ("local", "test"))
        and settings.PG_MODE == "sandbox"
        and not settings.ALLOW_SANDBOX_PAYMENTS
    ):
        raise HTTPException(status_code=503, detail="Sandbox payments are disabled in non-local environments")


_sandbox_guard = [Depends(_block_sandbox_outside_local)]


@router.post("/prepare", dependencies=_sandbox_guard, summary="Prepare Payment (buyer)")
def prepare(
    body: PaymentPrepare,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> Any:
    return _ok(payment_service.prepare_payment(db, current_user, body.transaction_id, body.amount))


@router.post("/confirm", dependencies=_sandbox_guard, summary="Confirm Payment (buyer) — holds funds in escrow")
def confirm(
    body: PaymentConfirm,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> Any:
    return _ok(payment_service.confirm_payment(db, current_user, body.order_id, body.payment_key, body.amount))


@router.post("/cancel", dependencies=_sandbox_guard, summary="Cancel or refund before delivery (buyer or ADMIN+)")
def cancel(
    body: PaymentCancel,
    request: Request,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> Any:
    return _ok(payment_service.cancel_payment(
        db, current_user, deps.get_client_ip(request), body.order_id, body.reason,
    ))


async def _raw_body(request: Request) -> bytes:
    return await request.body()


@router.post("/webhook/toss", summary="Toss Payments webhook (HMAC-SHA256 signed)")
def toss_webhook(
    raw: bytes = Depends(_raw_body),
    signature: str = Header("", alias="tosspayments-webhook-signature"),
    transmission_time: str = Header("", alias="tosspayments-webhook-transmission-time"),
    db: Session = Depends(deps.get_db),
) -> Any:
    # 순서 고정: 설정(503) → 서명(401) → 페이로드 조회
    if not settings.TOSS_WEBHOOK_SECRET:
        raise HTTPException(status_code=503, detail="Webhook is not configured")
    if not pg_provider.verify_webhook(raw, signature, settings.TOSS_WEBHOOK_SECRET, transmission_time):
        raise HTTPException(status_code=401, detail="Invalid webhook signature")
    try:
        payload = json.loads(raw)
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Invalid webhook payload")
    payment = payment_service.handle_toss_webhook(db, payload)
    return {"status": "success", "data": {"paymentStatus": payment.status}}


# 정적 경로는 /{payment_id}보다 먼저 선언해야 한다
@router.get("/mine", summary="List My Payments (as buyer or seller)")
def list_my_payments(
    role: Optional[Literal["buyer", "seller"]] = None,
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> Any:
    mine = {"buyer": Payment.buyer_id == current_user.id, "seller": Payment.seller_id == current_user.id}
    query = db.query(Payment).filter(mine[role] if role else or_(*mine.values()))
    return _page(query, Payment.id.desc(), PaymentOut, page, limit)


@router.get("/tax-invoices/mine", summary="List tax invoices I issued or received")
def list_my_tax_invoices(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> Any:
    query = db.query(TaxInvoice).filter(or_(
        TaxInvoice.issuer_user_id == current_user.id, TaxInvoice.recipient_user_id == current_user.id,
    ))
    return _page(query, TaxInvoice.id.desc(), TaxInvoiceOut, page, limit)


@router.get("/{payment_id}", summary="Get Payment (party or MODERATOR+)")
def get_payment(
    payment_id: int,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> Any:
    payment = db.get(Payment, payment_id)
    if not payment:
        raise HTTPException(status_code=404, detail="Payment not found")
    if current_user.id not in (payment.buyer_id, payment.seller_id) and not payment_service.is_admin(
        current_user, "MODERATOR"
    ):
        raise HTTPException(status_code=403, detail="Not authorized")
    return _ok(payment)


@router.post("/{payment_id}/deliver", summary="Mark as delivered (seller or ADMIN+)")
def deliver(
    payment_id: int,
    body: PaymentDeliver,
    request: Request,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> Any:
    return _ok(payment_service.mark_delivered(
        db, current_user, deps.get_client_ip(request), payment_id, body.delivery_type,
    ))


@router.post("/{payment_id}/confirm-purchase", summary="Confirm purchase (buyer or ADMIN+)")
def confirm_purchase(
    payment_id: int,
    request: Request,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> Any:
    return _ok(payment_service.confirm_purchase(db, current_user, deps.get_client_ip(request), payment_id))


@router.post("/{payment_id}/dispute", summary="Open a dispute (buyer or seller)")
def dispute(
    payment_id: int,
    body: PaymentDispute,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> Any:
    return _ok(payment_service.open_dispute(db, current_user, payment_id, body.reason))
