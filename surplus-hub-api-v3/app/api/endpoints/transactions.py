from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api import deps
from app.core.cache import invalidate_material_caches
from app.core.config import settings
from app.core.notify import notify
from app.crud.crud_material import crud_material
from app.crud.crud_transaction import crud_transaction
from app.models.payment import Payment
from app.models.review import Review
from app.models.user import User
from app.schemas.transaction import TransactionCreate

router = APIRouter()


def _latest_payments(db: Session, transaction_ids: list[int]) -> dict[int, dict]:
    """거래별 가장 최근 안전결제의 요약. 자세한 내용은 GET /payments/{id}가 준다."""
    rows = db.query(Payment.transaction_id, Payment.id, Payment.status).filter(
        Payment.transaction_id.in_(transaction_ids),
    ).order_by(Payment.id)
    return {tx_id: {"id": payment_id, "status": status} for tx_id, payment_id, status in rows}


def _format_transaction(t, has_reviewed: bool = False, payment: Optional[dict] = None):
    return {
        "id": t.id,
        "materialId": t.material_id,
        "materialTitle": t.material.title if t.material else None,
        "sellerId": t.seller_id,
        "sellerName": t.seller.name if t.seller else None,
        "buyerId": t.buyer_id,
        "buyerName": t.buyer.name if t.buyer else None,
        "price": t.price,
        "quantity": t.quantity,
        "status": t.status,
        "hasReviewed": bool(has_reviewed),
        "note": t.note,
        "payment": payment,
        "paymentAvailable": settings.accepts_payment(t.seller_id, t.price or 0),
        "createdAt": t.created_at.isoformat() if t.created_at else None,
        "confirmedAt": t.confirmed_at.isoformat() if t.confirmed_at else None,
        "completedAt": t.completed_at.isoformat() if t.completed_at else None,
    }


@router.post(
    "/",
    summary="Create Transaction",
    description="Initiate a transaction for a material (buyer action).",
)
def create_transaction(
    tx_in: TransactionCreate,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> Any:
    material = crud_material.get(db, id=tx_in.material_id)
    if not material:
        raise HTTPException(status_code=404, detail="Material not found")

    if material.seller_id == current_user.id:
        raise HTTPException(status_code=400, detail="Cannot buy your own material")

    try:
        tx = crud_transaction.create_transaction(
            db,
            material_id=material.id,
            seller_id=material.seller_id,
            buyer_id=current_user.id,
            quantity=tx_in.quantity,
            note=tx_in.note,
        )
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    invalidate_material_caches()

    # Notify the seller of the incoming purchase request
    item = f"'{material.title}'"
    if tx.quantity < (material.quantity or 1):  # 일부 수량 구매
        item += f" {tx.quantity}{material.quantity_unit or '개'}"
    notify(
        db,
        user_id=tx.seller_id,
        type="TRANSACTION",
        title="거래 요청이 도착했어요",
        body=f"{current_user.name}님이 {item} 구매를 요청했습니다.",
        reference_type="material",
        reference_id=material.id,
    )

    return {"status": "success", "data": _format_transaction(tx)}


@router.get(
    "/",
    summary="List My Transactions",
    description="Get current user's transactions (as buyer or seller).",
)
def list_transactions(
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
    page: int = 1,
    limit: int = 20,
    role: Optional[Literal["seller", "buyer"]] = Query(None, description="Filter by role: 'seller' or 'buyer'"),
) -> Any:
    skip = (page - 1) * limit
    transactions, total = crud_transaction.get_user_transactions(
        db, user_id=current_user.id, skip=skip, limit=limit, role=role
    )

    material_ids = [t.material_id for t in transactions if t.material_id is not None]
    reviewed_material_ids = set()
    if material_ids:
        rows = (
            db.query(Review.material_id)
            .filter(
                Review.reviewer_id == current_user.id,
                Review.material_id.in_(material_ids),
            )
            .all()
        )
        reviewed_material_ids = {r[0] for r in rows if r[0] is not None}

    payments = _latest_payments(db, [t.id for t in transactions])
    total_pages = (total + limit - 1) // limit if total > 0 else 0

    return {
        "status": "success",
        "data": [
            _format_transaction(
                t, has_reviewed=(t.material_id in reviewed_material_ids), payment=payments.get(t.id),
            )
            for t in transactions
        ],
        "meta": {
            "totalCount": total,
            "page": page,
            "limit": limit,
            "hasNextPage": page < total_pages,
            "totalPages": total_pages,
        },
    }


@router.get(
    "/{transaction_id}",
    summary="Get Transaction Detail",
)
def get_transaction(
    transaction_id: int,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> Any:
    tx = crud_transaction.get(db, id=transaction_id)
    if not tx:
        raise HTTPException(status_code=404, detail="Transaction not found")

    # Only participants can view
    if tx.seller_id != current_user.id and tx.buyer_id != current_user.id:
        raise HTTPException(status_code=403, detail="Not authorized")

    has_reviewed = (
        db.query(Review.id)
        .filter(Review.reviewer_id == current_user.id, Review.material_id == tx.material_id)
        .first()
        is not None
    )
    return {"status": "success", "data": _format_transaction(
        tx, has_reviewed=has_reviewed, payment=_latest_payments(db, [tx.id]).get(tx.id),
    )}


@router.patch(
    "/{transaction_id}/confirm",
    summary="Confirm Transaction",
    description="Seller confirms the transaction.",
)
def confirm_transaction(
    transaction_id: int,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> Any:
    tx = crud_transaction.get(db, id=transaction_id)
    if not tx:
        raise HTTPException(status_code=404, detail="Transaction not found")

    if tx.seller_id != current_user.id:
        raise HTTPException(status_code=403, detail="Only seller can confirm")

    if tx.status != "PENDING":
        raise HTTPException(status_code=400, detail="이미 처리된 거래 요청입니다")

    try:
        tx = crud_transaction.confirm_transaction(db, db_obj=tx)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    invalidate_material_caches()

    # Notify the buyer that the seller accepted. 안전결제가 열려 있으면 결제 화면으로 바로 보낸다
    payable = settings.accepts_payment(tx.seller_id, tx.price)
    notify(
        db,
        user_id=tx.buyer_id,
        type="TRANSACTION",
        title="거래가 확정되었어요",
        body=f"{current_user.name}님이 거래를 확정했습니다." + (" 이제 안전결제로 결제할 수 있어요." if payable else ""),
        reference_type="transaction" if payable else "material",
        reference_id=tx.id if payable else tx.material_id,
    )

    return {"status": "success", "data": _format_transaction(tx)}


@router.patch(
    "/{transaction_id}/complete",
    summary="Complete Transaction",
    description="Mark transaction as completed (either party).",
)
def complete_transaction(
    transaction_id: int,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> Any:
    tx = crud_transaction.get(db, id=transaction_id)
    if not tx:
        raise HTTPException(status_code=404, detail="Transaction not found")

    if tx.seller_id != current_user.id and tx.buyer_id != current_user.id:
        raise HTTPException(status_code=403, detail="Not authorized")

    if tx.status != "CONFIRMED":
        raise HTTPException(status_code=400, detail="확정된 거래만 완료할 수 있습니다")

    try:
        tx = crud_transaction.complete_transaction(db, db_obj=tx)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    invalidate_material_caches()

    return {"status": "success", "data": _format_transaction(tx)}
