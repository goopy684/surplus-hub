"""관리자 결제 분쟁·수수료·정산·세금계산서. api.py가 prefix="/admin"으로 등록한다."""

from datetime import datetime, timezone
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from app.api import deps
from app.models import payment as m
from app.models.payment import Payment, Settlement, TaxInvoice
from app.models.user import User
from app.schemas.payment import (
    CommissionSettingOut, CommissionSettingUpdate, DisputeResolve, PaymentOut, SettlementOut, TaxInvoiceIssue,
    TaxInvoiceOut,
)
from app.services import payment_service

router = APIRouter()

viewer = deps.get_current_admin_user("MODERATOR")
operator = deps.get_current_admin_user("ADMIN")


def _ok(data: Any) -> dict:
    return {"status": "success", "data": data}


def _settlements_out(db: Session, rows: list[Settlement]) -> list[SettlementOut]:
    invoices = dict(
        db.query(TaxInvoice.settlement_id, TaxInvoice.nts_confirm_num).filter(
            TaxInvoice.settlement_id.in_([s.id for s in rows]),
            TaxInvoice.status == m.ISSUED,
            TaxInvoice.issuer_type == m.PLATFORM_COMMISSION,
        ).all()
    )
    return [
        SettlementOut.model_validate(s).model_copy(update={
            "seller_name": s.seller.name if s.seller else None,
            "platform_invoice_num": invoices.get(s.id),
        })
        for s in rows
    ]


# ─── 분쟁 ────────────────────────────────────────────────────────────────────

@router.post("/payments/{payment_id}/resolve-dispute", summary="Resolve a dispute (ADMIN+)")
def resolve_dispute(
    payment_id: int,
    body: DisputeResolve,
    request: Request,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(operator),
) -> Any:
    return _ok(PaymentOut.model_validate(payment_service.resolve_dispute(
        db, current_user, deps.get_client_ip(request), payment_id, body.resolution, body.note,
    )))


# ─── 수수료 설정 ─────────────────────────────────────────────────────────────

@router.get("/commission/settings", summary="Current commission settings (MODERATOR+)")
def get_commission_settings(db: Session = Depends(deps.get_db), current_user: User = Depends(viewer)) -> Any:
    return _ok(CommissionSettingOut.model_validate(payment_service.get_commission_setting(db)))


@router.put("/commission/settings", summary="Update commission settings (ADMIN+)")
def put_commission_settings(
    body: CommissionSettingUpdate,
    request: Request,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(operator),
) -> Any:
    return _ok(CommissionSettingOut.model_validate(payment_service.update_commission_setting(
        db, current_user, deps.get_client_ip(request), body.model_dump(exclude_unset=True),
    )))


# ─── 정산 (정적 경로는 /settlements/{id}보다 먼저) ───────────────────────────

@router.get("/settlements", summary="List settlements (MODERATOR+)")
def list_settlements(
    status: Optional[Literal["PENDING", "COMPLETED"]] = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(viewer),
) -> Any:
    query = db.query(Settlement)
    if status:
        query = query.filter(Settlement.status == status)
    rows = (
        query.options(joinedload(Settlement.seller)).order_by(Settlement.id.desc()).offset(skip).limit(limit).all()
    )
    return _ok({"items": _settlements_out(db, rows), "total": query.count()})


@router.get("/settlements/summary", summary="Settlement totals (MODERATOR+)")
def settlement_summary(db: Session = Depends(deps.get_db), current_user: User = Depends(viewer)) -> Any:
    by_status = {
        row[0]: row[1:] for row in db.query(
            Settlement.status, func.count(Settlement.id), func.sum(Settlement.net_amount),
            func.sum(Settlement.commission_amount),
        ).group_by(Settlement.status)
    }
    pending = by_status.get(m.PENDING, (0, 0, 0))
    completed = by_status.get(m.COMPLETED, (0, 0, 0))
    unsettled = db.query(func.count(Payment.id), func.coalesce(func.sum(Payment.amount), 0)).filter(
        Payment.status == m.CONFIRMED, Payment.settlement_id.is_(None),
    ).one()
    # Postgres의 SUM(bigint)은 Decimal이라 JSON에서 문자열이 되지 않게 int로 바꾼다
    return _ok({
        "unsettledCount": unsettled[0],
        "unsettledAmount": int(unsettled[1]),
        "pendingCount": pending[0],
        "pendingNetAmount": int(pending[1]),
        "completedCount": completed[0],
        "completedNetAmount": int(completed[1]),
        "completedCommissionAmount": int(completed[2]),
        "disputedCount": db.query(func.count(Payment.id)).filter(Payment.status == m.DISPUTED).scalar(),
    })


@router.post("/settlements/aggregate", summary="Aggregate confirmed payments per seller (ADMIN+)")
def aggregate_settlements(
    request: Request, db: Session = Depends(deps.get_db), current_user: User = Depends(operator),
) -> Any:
    rows = payment_service.aggregate_settlements(db, current_user, deps.get_client_ip(request))
    return _ok({"items": _settlements_out(db, rows), "total": len(rows)})


@router.post("/settlements/auto-confirm", summary="Auto-confirm overdue deliveries (ADMIN+)")
def auto_confirm(
    request: Request, db: Session = Depends(deps.get_db), current_user: User = Depends(operator),
) -> Any:
    ids = payment_service.auto_confirm_due_payments(
        db, datetime.now(timezone.utc), admin=current_user, ip=deps.get_client_ip(request),
    )
    return _ok({"confirmedCount": len(ids), "paymentIds": ids})


@router.get("/settlements/{settlement_id}", summary="Settlement detail with payments (MODERATOR+)")
def get_settlement(
    settlement_id: int, db: Session = Depends(deps.get_db), current_user: User = Depends(viewer),
) -> Any:
    settlement = db.get(Settlement, settlement_id)
    if not settlement:
        raise HTTPException(status_code=404, detail="Settlement not found")
    payments = db.query(Payment).filter(Payment.settlement_id == settlement_id).order_by(Payment.id).all()
    return _ok({
        **_settlements_out(db, [settlement])[0].model_dump(by_alias=True),
        "payments": [PaymentOut.model_validate(p) for p in payments],
    })


@router.post("/settlements/{settlement_id}/process", summary="Mark a settlement as paid out (ADMIN+)")
def process_settlement(
    settlement_id: int,
    request: Request,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(operator),
) -> Any:
    settlement = payment_service.process_settlement(db, current_user, deps.get_client_ip(request), settlement_id)
    return _ok(_settlements_out(db, [settlement])[0])


# ─── 세금계산서 ──────────────────────────────────────────────────────────────

@router.get("/tax-invoices", summary="List tax invoices (MODERATOR+)")
def list_tax_invoices(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(viewer),
) -> Any:
    query = db.query(TaxInvoice)
    rows = query.order_by(TaxInvoice.id.desc()).offset(skip).limit(limit).all()
    return _ok({"items": [TaxInvoiceOut.model_validate(r) for r in rows], "total": query.count()})


@router.post("/tax-invoices/issue", summary="Issue a tax invoice (ADMIN+)")
def issue_tax_invoice(
    body: TaxInvoiceIssue,
    request: Request,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(operator),
) -> Any:
    return _ok(TaxInvoiceOut.model_validate(payment_service.issue_tax_invoice(
        db, current_user, deps.get_client_ip(request), body.issuer_type, body.settlement_id, body.payment_id,
    )))
