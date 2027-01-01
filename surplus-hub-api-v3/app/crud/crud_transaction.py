from typing import List, Optional
from datetime import datetime, timezone

from sqlalchemy import desc, func, or_, select
from sqlalchemy.orm import Session, joinedload

from app.crud.base import CRUDBase
from app.models.chat import ChatRoom
from app.models.material import Material
from app.models.payment import IN_PROGRESS_STATUSES, Payment
from app.models.transaction import Transaction
from app.schemas.transaction import TransactionCreate


def split_price(price: int, quantity: int, available: int) -> int:
    """수량 비례 가격. 프론트 calcSplitPrice(Math.round(price*q/available))와 같은 값이어야 한다."""
    if price <= 0 or quantity >= available:  # 무료나눔은 일부 수량도 0원
        return price
    # 정수 반올림(half-up): round(price*q/available)
    return max(1, (2 * price * quantity + available) // (2 * available))


class StockConflictError(ValueError):
    """확정된 거래 수량과 재고가 맞지 않는 변경 (API 409)."""


def confirmed_quantity(db: Session, material: Material, exclude_id: Optional[int] = None) -> int:
    """확정됐지만 아직 완료 안 된 수량 합. 완료 때 재고에서 빠질 몫이다. quantity None = 레거시 전체 구매."""
    query = db.query(
        func.coalesce(func.sum(func.coalesce(Transaction.quantity, material.quantity or 1)), 0)
    ).filter(
        Transaction.material_id == material.id,
        Transaction.status == "CONFIRMED",
    )
    if exclude_id is not None:
        query = query.filter(Transaction.id != exclude_id)
    return query.scalar()


def has_payment_in_progress(db: Session, transaction_ids: List[int]) -> bool:
    """안전결제로 받은(또는 입금을 기다리는) 돈이 걸려 있어 결제 밖에서 끝내면 안 되는 거래가 있는가."""
    if not transaction_ids:
        return False
    return db.query(Payment.id).filter(
        Payment.transaction_id.in_(transaction_ids), Payment.status.in_(IN_PROGRESS_STATUSES),
    ).first() is not None


def lock_material(db: Session, material_id: int) -> Optional[Material]:
    # Lock the material row to prevent race conditions
    # populate_existing: 엔드포인트가 이미 읽어 둔 객체가 세션에 있어도 잠금 시점 값으로 다시 채운다
    return db.execute(
        select(Material)
        .where(Material.id == material_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


class CRUDTransaction(CRUDBase[Transaction, TransactionCreate, dict]):
    def create_transaction(
        self,
        db: Session,
        *,
        material_id: int,
        seller_id: int,
        buyer_id: int,
        quantity: Optional[int] = None,
        note: Optional[str] = None,
    ) -> Transaction:
        material = lock_material(db, material_id)

        if not material or material.status != "ACTIVE":
            raise ValueError("Material is not available for transaction")

        available = material.quantity or 1
        quantity = quantity or available
        if quantity > available:
            raise ValueError(
                f"Requested quantity ({quantity}) exceeds available stock ({available})"
            )

        # 전체 구매만 예약 처리. 일부 구매는 남은 수량을 다른 구매자가 살 수 있게 ACTIVE 유지
        if quantity == available:
            material.status = "RESERVED"

        db_obj = Transaction(
            material_id=material_id,
            seller_id=seller_id,
            buyer_id=buyer_id,
            price=split_price(material.price, quantity, available),
            quantity=quantity,
            note=note,
        )
        db.add(db_obj)
        db.commit()
        db.refresh(db_obj)
        return db_obj

    def get_user_transactions(
        self, db: Session, *, user_id: int, skip: int = 0, limit: int = 20, role: Optional[str] = None
    ) -> tuple[List[Transaction], int]:
        query = db.query(Transaction).options(
            joinedload(Transaction.seller),
            joinedload(Transaction.buyer),
            joinedload(Transaction.material),
        )

        if role == "seller":
            query = query.filter(Transaction.seller_id == user_id)
        elif role == "buyer":
            query = query.filter(Transaction.buyer_id == user_id)
        else:
            query = query.filter(
                or_(
                    Transaction.seller_id == user_id,
                    Transaction.buyer_id == user_id,
                )
            )

        query = query.order_by(desc(Transaction.created_at))

        total = query.count()
        items = query.offset(skip).limit(limit).all()
        return items, total

    def confirm_transaction(
        self, db: Session, *, db_obj: Transaction
    ) -> Transaction:
        # 매물 행 잠금으로 같은 매물의 확정·완료를 직렬화한다 (동시 확정 두 건이 같은 재고를 보지 않도록)
        material = lock_material(db, db_obj.material_id)
        db.refresh(db_obj, with_for_update=True)
        if db_obj.status != "PENDING":
            raise ValueError("이미 처리된 거래 요청입니다")
        if material:
            remaining = material.quantity or 1
            requested = db_obj.quantity or remaining
            available = remaining - confirmed_quantity(db, material, exclude_id=db_obj.id)
            if requested > available:
                raise StockConflictError(
                    f"남은 재고가 부족해 거래를 확정할 수 없습니다 "
                    f"(요청 {requested}개, 확정 가능 {max(available, 0)}개)"
                )
        db_obj.status = "CONFIRMED"
        db_obj.confirmed_at = datetime.now(timezone.utc)
        db.add(db_obj)
        db.commit()
        db.refresh(db_obj)
        return db_obj

    def complete_transaction(
        self, db: Session, *, db_obj: Transaction
    ) -> Transaction:
        material = lock_material(db, db_obj.material_id)
        # 같은 거래를 양측이 동시에 완료(또는 재시도)해도 재고를 두 번 차감하지 않도록 잠금 후 다시 확인
        db.refresh(db_obj, with_for_update=True)
        if db_obj.status != "CONFIRMED":
            raise ValueError("확정된 거래만 완료할 수 있습니다")
        # 구매확정이 끝난 결제는 IN_PROGRESS가 아니므로 결제 서비스가 부르는 완료는 통과한다
        if has_payment_in_progress(db, [db_obj.id]):
            raise ValueError("안전결제로 진행 중인 거래입니다. 구매확정을 하면 자동으로 완료됩니다")
        sold = False
        if material:
            remaining = material.quantity or 1
            quantity = db_obj.quantity
            if quantity is not None and quantity > remaining:
                raise ValueError(
                    f"남은 재고가 부족해 거래를 완료할 수 없습니다 (요청 {quantity}개, 남은 재고 {remaining}개)"
                )
            if quantity is None or quantity == remaining:
                sold = True
            elif material.status == "SOLD":
                raise ValueError("이미 판매 완료된 매물입니다")
            else:
                # 일부 수량 판매: 잔여 수량·가격 차감 후 계속 판매
                # 가격은 요청 시점 tx.price가 아니라 현재 묶음 가격 기준으로 차감 (요청 후 판매자가 가격을 바꿨을 수 있음)
                material.price = max(0, material.price - split_price(material.price, quantity, remaining))
                material.quantity = remaining - quantity
                db_obj.is_partial = True
                # 남은 수량으로는 기존 전체 구매 예약을 채울 수 없으므로 예약을 풀어준다
                if material.status == "RESERVED":
                    material.status = "ACTIVE"

        db_obj.status = "COMPLETED"
        db_obj.completed_at = datetime.now(timezone.utc)
        db.add(db_obj)
        if sold:
            # crud_material이 이 모듈을 import하므로 순환 import를 피해 여기서 가져온다.
            from app.crud.crud_material import crud_material

            # close_sale이 남은 PENDING/CONFIRMED 요청을 DB에서 조회해 취소하므로,
            # 이 거래의 COMPLETED를 먼저 flush해야 함께 취소되지 않는다.
            db.flush()
            # update_status commits, voids other open requests (close_sale) and notifies likers
            crud_material.update_status(db, db_obj=material, status="SOLD")
        else:
            db.commit()
        db.refresh(db_obj)
        return db_obj

    def close_sale(
        self, db: Session, *, material: Material, buyer_id: Optional[int]
    ) -> None:
        """Listing is going SOLD: record the sale to buyer_id (if named) and void other open requests.

        Sellers mark SOLD themselves, so this is where most completed transactions
        come from. The buyer must have chatted about this listing — anything else
        would let a seller fabricate sales (and reviews) with arbitrary users.
        Caller commits.
        """
        if buyer_id is not None and not db.query(ChatRoom.id).filter(
            ChatRoom.material_id == material.id,
            ChatRoom.seller_id == material.seller_id,
            ChatRoom.buyer_id == buyer_id,
        ).first():
            raise ValueError("buyerId must be a chat partner on this material")

        open_txs = db.query(Transaction).filter(
            Transaction.material_id == material.id,
            Transaction.status.in_(("PENDING", "CONFIRMED")),
        ).order_by(Transaction.id).with_for_update().all()
        if has_payment_in_progress(db, [t.id for t in open_txs]):
            raise StockConflictError("안전결제로 진행 중인 거래가 있어 판매완료로 바꿀 수 없습니다")
        sale = next((t for t in open_txs if t.buyer_id == buyer_id), None)
        for t in open_txs:
            if t is not sale:
                t.status = "CANCELLED"
        if buyer_id is None:
            return

        now = datetime.now(timezone.utc)
        if sale is None:
            sale = Transaction(
                material_id=material.id,
                seller_id=material.seller_id,
                buyer_id=buyer_id,
                price=material.price,
                confirmed_at=now,
            )
            db.add(sale)
        sale.status = "COMPLETED"
        sale.completed_at = now

    def cancel_refunded(self, db: Session, *, transaction_id: int) -> None:
        """안전결제가 환불된 거래를 취소하고, 이 거래가 예약해 둔 매물을 다시 판매중으로 돌린다."""
        tx = self.get(db, id=transaction_id)
        if tx is None:
            return
        material = lock_material(db, tx.material_id)
        db.refresh(tx, with_for_update=True)
        if tx.status == "CONFIRMED":
            tx.status = "CANCELLED"
            db.flush()
            others = db.query(Transaction.id).filter(
                Transaction.material_id == tx.material_id, Transaction.status.in_(("PENDING", "CONFIRMED")),
            ).first()
            if material and material.status == "RESERVED" and others is None:
                material.status = "ACTIVE"
        db.commit()

    def cancel_completed(self, db: Session, *, material_id: int) -> None:
        """Seller put a SOLD listing back on sale: the sale didn't happen. Caller commits.

        매물이 판매중으로 남았던 일부 수량 판매(is_partial)는 실제로 성사된 거래이므로 유지한다.
        """
        db.query(Transaction).filter(
            Transaction.material_id == material_id,
            Transaction.status == "COMPLETED",
            Transaction.is_partial.is_(False),
        ).update({"status": "CANCELLED"}, synchronize_session=False)


crud_transaction = CRUDTransaction(Transaction)
