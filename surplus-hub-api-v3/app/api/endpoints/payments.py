import json
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from sqlalchemy import or_
from sqlalchemy.orm import Session, joinedload

from app.api import deps
from app.core.banks import bank_name
from app.core.config import settings
from app.models.payment import ISSUED, Payment, SellerPayoutAccount, TaxInvoice
from app.models.transaction import Transaction
from app.models.user import User
from app.schemas.payment import (
    PaymentCancel, PaymentConfigOut, PaymentConfirm, PaymentDeliver, PaymentDispute, PaymentPrepare,
    PayoutAccountOut, PayoutAccountUpdate, RefundAccountUpdate, SellerInfoOut, TaxInvoiceOut, payment_out,
)
from app.services import bolta, payment_service, tax_invoice_service
from app.services.pg_provider import pg_provider

router = APIRouter()


def _ok(payment: Payment, viewer: User) -> dict:
    return {"status": "success", "data": payment_out(payment, viewer_id=viewer.id)}


def _page(query, order_by, to_out, page: int, limit: int) -> dict:
    total = query.count()
    rows = query.order_by(order_by).offset((page - 1) * limit).limit(limit).all()
    total_pages = (total + limit - 1) // limit
    return {
        "status": "success",
        "data": [to_out(r) for r in rows],
        "meta": {
            "totalCount": total, "page": page, "limit": limit,
            "hasNextPage": page < total_pages, "totalPages": total_pages,
        },
    }


def _block_sandbox_outside_local() -> None:
    """운영 환경에서 과금 없는 sandbox 결제가 실제 결제처럼 처리되지 않게 막는다."""
    if settings.PG_MODE == "sandbox" and not settings.payments_enabled:
        raise HTTPException(status_code=503, detail="Sandbox payments are disabled in non-local environments")


_sandbox_guard = [Depends(_block_sandbox_outside_local)]


@router.post("/prepare", dependencies=_sandbox_guard, summary="Prepare Payment (buyer)")
def prepare(
    body: PaymentPrepare,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> Any:
    return _ok(payment_service.prepare_payment(db, current_user, body.transaction_id, body.amount), current_user)


@router.post("/confirm", dependencies=_sandbox_guard, summary="Confirm Payment (buyer) — holds funds in escrow")
def confirm(
    body: PaymentConfirm,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> Any:
    return _ok(payment_service.confirm_payment(
        db, current_user, body.order_id, body.payment_key, body.amount,
    ), current_user)


@router.post("/cancel", dependencies=_sandbox_guard, summary="Cancel or refund before delivery (buyer or ADMIN+)")
def cancel(
    body: PaymentCancel,
    request: Request,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> Any:
    return _ok(payment_service.cancel_payment(
        db, current_user, deps.get_client_ip(request), body.order_id, body.reason,
    ), current_user)


async def _raw_body(request: Request) -> bytes:
    return await request.body()


def _webhook_payload(raw: bytes) -> dict:
    try:
        payload = json.loads(raw)
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Invalid webhook payload")
    return payload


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
    payment = payment_service.handle_toss_webhook(db, _webhook_payload(raw))
    return {"status": "success", "data": {"paymentStatus": payment.status if payment else None}}


@router.post("/webhook/bolta", summary="Bolta tax invoice webhook (Standard Webhooks signed)")
def bolta_webhook(
    raw: bytes = Depends(_raw_body),
    event_id: str = Header("", alias="webhook-id"),
    timestamp: str = Header("", alias="webhook-timestamp"),
    signature: str = Header("", alias="webhook-signature"),
    db: Session = Depends(deps.get_db),
) -> Any:
    if not settings.BOLTA_WEBHOOK_SECRET:
        raise HTTPException(status_code=503, detail="Webhook is not configured")
    if not bolta.verify_webhook(raw, event_id, timestamp, signature, settings.BOLTA_WEBHOOK_SECRET):
        raise HTTPException(status_code=401, detail="Invalid webhook signature")
    invoice = tax_invoice_service.handle_bolta_webhook(db, _webhook_payload(raw))
    return {"status": "success", "data": {"invoiceStatus": invoice.status if invoice else None}}


# 정적 경로는 /{payment_id}보다 먼저 선언해야 한다
@router.get("/config", summary="Public checkout configuration")
def get_config(db: Session = Depends(deps.get_db)) -> Any:
    enabled, commission = settings.payments_enabled, payment_service.get_commission_setting(db)
    return {"status": "success", "data": PaymentConfigOut(
        enabled=enabled, limited=settings.payments_limited, mode=settings.PG_MODE,
        client_key=settings.TOSS_CLIENT_KEY if enabled and settings.PG_MODE == "production" else None,
        methods=list(settings.PAYMENT_METHODS),
        direct_auto_confirm_days=commission.direct_auto_confirm_days,
        delivery_auto_confirm_days=commission.delivery_auto_confirm_days,
    )}


def _payout_account_out(account: Optional[SellerPayoutAccount], seller: User) -> dict:
    if account is None:
        return {"status": "success", "data": None}
    # 은행 이름·사업자번호는 다른 곳에서 오는 값이라 검증 전에 채운다
    fields = {f: getattr(account, f) for f in PayoutAccountOut.model_fields if hasattr(account, f)}
    fields.update(
        bank_name=bank_name(account.bank_code),
        business_number=None if account.business_type == "INDIVIDUAL" else seller.business_number,
    )
    return {"status": "success", "data": PayoutAccountOut(**fields)}


@router.get("/payout-account", summary="My settlement bank account (masked)")
def get_payout_account(
    db: Session = Depends(deps.get_db), current_user: User = Depends(deps.get_current_active_user),
) -> Any:
    return _payout_account_out(payment_service.get_payout_account(db, current_user), current_user)


@router.put("/payout-account", summary="Register or replace my settlement bank account")
def put_payout_account(
    body: PayoutAccountUpdate,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> Any:
    return _payout_account_out(
        payment_service.save_payout_account(db, current_user, body.model_dump()), current_user,
    )


@router.get("/seller-info", summary="Seller identity to show before checkout (buyer)")
def get_seller_info(
    transaction_id: int = Query(alias="transactionId"),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> Any:
    account, seller = payment_service.get_seller_info(db, current_user, transaction_id)
    if account is None:
        info = SellerInfoOut(registered=False)
    elif account.business_type == "INDIVIDUAL":
        info = SellerInfoOut(registered=True, business_type=account.business_type)
    else:
        info = SellerInfoOut(
            registered=True, business_type=account.business_type, company_name=account.company_name,
            representative_name=account.representative_name, business_number=seller.business_number,
            business_address=account.business_address, phone=account.phone,
        )
    return {"status": "success", "data": info}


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
    query = query.options(
        joinedload(Payment.transaction).options(
            joinedload(Transaction.material), joinedload(Transaction.buyer), joinedload(Transaction.seller),
        )
    )
    return _page(query, Payment.id.desc(), lambda p: payment_out(p, viewer_id=current_user.id), page, limit)


@router.get("/tax-invoices/mine", summary="List tax invoices I issued or received")
def list_my_tax_invoices(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> Any:
    query = db.query(TaxInvoice).filter(TaxInvoice.status == ISSUED, or_(
        TaxInvoice.issuer_user_id == current_user.id, TaxInvoice.recipient_user_id == current_user.id,
    ))
    return _page(query, TaxInvoice.id.desc(), TaxInvoiceOut.model_validate, page, limit)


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
    return _ok(payment, current_user)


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
    ), current_user)


@router.post("/{payment_id}/confirm-purchase", summary="Confirm purchase (buyer or ADMIN+)")
def confirm_purchase(
    payment_id: int,
    request: Request,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> Any:
    return _ok(
        payment_service.confirm_purchase(db, current_user, deps.get_client_ip(request), payment_id), current_user,
    )


@router.post("/{payment_id}/dispute", summary="Open a dispute (buyer or seller)")
def dispute(
    payment_id: int,
    body: PaymentDispute,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> Any:
    return _ok(payment_service.open_dispute(db, current_user, payment_id, body.reason), current_user)


@router.put("/{payment_id}/refund-account", summary="Set refund account for a virtual-account payment (buyer)")
def set_refund_account(
    payment_id: int,
    body: RefundAccountUpdate,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> Any:
    return _ok(payment_service.set_refund_account(
        db, current_user, payment_id, body.bank_code, body.account_number, body.holder_name,
    ), current_user)


@router.post(
    "/{payment_id}/sandbox-deposit", dependencies=_sandbox_guard,
    summary="Sandbox only: simulate a virtual-account deposit (buyer)",
)
def sandbox_deposit(
    payment_id: int,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> Any:
    return _ok(payment_service.simulate_deposit(db, current_user, payment_id), current_user)
