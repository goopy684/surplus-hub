"""세금계산서 발행과 결과 반영. 플랫폼 수수료는 정산 단위, 판매자 거래대금은 결제 단위로 한 장씩 발행한다."""

import logging
import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Any, Optional

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import payment as m
from app.models.payment import Payment, SellerPayoutAccount, Settlement, TaxInvoice
from app.models.user import User
from app.services.payment_service import (
    KST, _audit, _lock_or_404, _locked, _now, _require_same_pg, _require_settlement_pg, as_utc, round_half_up,
)
from app.services.tax_invoice_provider import (
    InvoiceRecipient, InvoiceRequest, InvoiceResult, TaxInvoiceProviderError, TaxInvoiceResultUnknown,
    get_tax_invoice_provider,
)

logger = logging.getLogger(__name__)

# 발행 요청의 응답을 받지 못했을 때, 이 시간이 지나도 조회되지 않으면 접수되지 않은 것으로 본다
NOT_FOUND_AFTER = timedelta(minutes=30)


def _has_active_invoice(db: Session, issuer_type: str, target) -> bool:
    return db.query(TaxInvoice.id).filter(
        TaxInvoice.status.in_(m.INVOICE_ACTIVE), TaxInvoice.issuer_type == issuer_type, target,
    ).first() is not None


def _seller_recipient(db: Session, seller: User) -> InvoiceRecipient:
    """수수료 계산서를 받을 사업자. 개인은 주민등록번호가 있어야 발행되는데 수집하지 않으므로 거절한다."""
    account = db.query(SellerPayoutAccount).filter(SellerPayoutAccount.user_id == seller.id).first()
    if account is None or account.business_type == m.INDIVIDUAL or not seller.business_number:
        raise HTTPException(status_code=409, detail="사업자로 등록한 판매자에게만 세금계산서를 발행할 수 있습니다")
    return InvoiceRecipient(
        business_number=seller.business_number, company_name=account.company_name,
        representative_name=account.representative_name, email=seller.email, address=account.business_address,
    )


def issue_tax_invoice(db: Session, admin: User, ip: Optional[str], issuer_type: str,
                      settlement_id: Optional[int], payment_id: Optional[int]) -> TaxInvoice:
    """발행을 요청한다. 결과가 바로 오지 않으면 ISSUING으로 남고 웹훅이나 조회가 마무리한다."""
    recipient = None
    if issuer_type == m.PLATFORM_COMMISSION:
        if settlement_id is None or payment_id is not None:
            raise HTTPException(status_code=400, detail="플랫폼 수수료 계산서는 settlementId만 지정해야 합니다")
        settlement = _lock_or_404(db, Settlement, Settlement.id == settlement_id)
        if settlement.status != m.COMPLETED:
            raise HTTPException(status_code=409, detail="지급 완료된 정산만 발행할 수 있습니다")
        _require_settlement_pg(db, settlement.id)  # 시험 정산의 계산서가 국세청으로 가지 않게 한다
        issuer_id, recipient_id, total = None, settlement.seller_id, settlement.commission_amount
        duplicate, supplied_at = TaxInvoice.settlement_id == settlement.id, settlement.processed_at
        item_name = f"안전결제 이용 수수료 (정산 {settlement.id})"
    else:
        if payment_id is None or settlement_id is not None:
            raise HTTPException(status_code=400, detail="판매자 계산서는 paymentId만 지정해야 합니다")
        payment = _lock_or_404(db, Payment, Payment.id == payment_id)
        if payment.status != m.SETTLED:
            raise HTTPException(status_code=409, detail="정산 완료된 결제만 발행할 수 있습니다")
        _require_same_pg(payment)
        settlement_id = payment.settlement_id
        issuer_id, recipient_id, total = payment.seller_id, payment.buyer_id, payment.amount
        duplicate, supplied_at = TaxInvoice.payment_id == payment.id, payment.settled_at
        item_name = f"자재 대금 (결제 {payment.id})"

    if total <= 0:
        raise HTTPException(status_code=400, detail="0원 세금계산서는 발행할 수 없습니다")
    if _has_active_invoice(db, issuer_type, duplicate):
        raise HTTPException(status_code=409, detail="이미 발행했거나 발행 중인 세금계산서가 있습니다")
    if issuer_type == m.PLATFORM_COMMISSION:
        recipient = _seller_recipient(db, settlement.seller)
    try:
        provider = get_tax_invoice_provider()
    except TaxInvoiceProviderError as e:
        db.rollback()
        raise HTTPException(status_code=503, detail=str(e))

    supply = round_half_up(Decimal(total) / Decimal("1.1"))
    request = InvoiceRequest(
        ref=f"TI-{uuid.uuid4().hex}", supply_date=as_utc(supplied_at).astimezone(KST).date(),
        supply_amount=supply, vat_amount=total - supply, item_name=item_name, recipient=recipient,
    )
    invoice = TaxInvoice(
        settlement_id=settlement_id, payment_id=payment_id, issuer_type=issuer_type,
        issuer_user_id=issuer_id, recipient_user_id=recipient_id, supply_amount=supply,
        vat_amount=total - supply, total_amount=total, supply_date=request.supply_date,
        provider=provider.name, provider_ref=request.ref, status=m.ISSUING, issued_at=_now(),
    )
    db.add(invoice)
    try:
        db.flush()
    except IntegrityError:  # 동시 요청: uq_tax_invoices_issued_*
        db.rollback()
        raise HTTPException(status_code=409, detail="이미 발행했거나 발행 중인 세금계산서가 있습니다")
    _audit(db, admin, ip, "ISSUE_TAX_INVOICE", "tax_invoice", invoice.id,
           {"issuerType": issuer_type, "settlementId": settlement_id, "paymentId": payment_id, "totalAmount": total})
    # 요청 전에 커밋한다. 응답을 못 받고 죽어도 ISSUING으로 남아 같은 계산서를 두 번 발행하지 않는다
    db.commit()
    try:
        result = provider.issue(request)
    except TaxInvoiceProviderError as e:
        result = InvoiceResult(m.FAILED, message=str(e))
    except TaxInvoiceResultUnknown as e:
        logger.error("tax invoice result unknown: ref=%s %s", request.ref, e)
        return invoice
    return _apply_result(db, invoice.id, result)


def _apply_result(db: Session, invoice_id: int, result: InvoiceResult) -> TaxInvoice:
    """발행 결과를 반영한다. 이미 끝난 계산서에 다시 온 결과는 무시한다."""
    invoice = db.execute(_locked(TaxInvoice, TaxInvoice.id == invoice_id)).scalar_one()
    if invoice.status != m.ISSUING:
        db.rollback()
        return invoice
    invoice.status = result.status
    invoice.provider_key = result.key or invoice.provider_key
    invoice.provider_message = result.message[:300] if result.message else None
    if result.status == m.ISSUED:
        invoice.nts_confirm_num, invoice.issued_at = result.confirm_num, _now()
    db.commit()
    return invoice


def sync_tax_invoice(db: Session, invoice_id: int) -> TaxInvoice:
    """발행 중인 계산서의 결과를 물어 반영한다."""
    invoice = db.get(TaxInvoice, invoice_id)
    if invoice is None:
        raise HTTPException(status_code=404, detail="대상을 찾을 수 없습니다")
    if invoice.status != m.ISSUING:
        return invoice
    try:
        provider = get_tax_invoice_provider()
        if provider.name != invoice.provider:
            raise TaxInvoiceResultUnknown(f"이 계산서를 요청한 발행 서비스({invoice.provider})가 연결되어 있지 않습니다")
        result = provider.lookup(invoice.provider_ref, invoice.provider_key)
    except (TaxInvoiceProviderError, TaxInvoiceResultUnknown) as e:
        raise HTTPException(status_code=502, detail=str(e))
    if result is None:
        if _now() - as_utc(invoice.issued_at) < NOT_FOUND_AFTER:
            return invoice
        result = InvoiceResult(m.FAILED, message="발행 서비스에 접수되지 않은 요청입니다. 다시 발행해 주세요")
    return _apply_result(db, invoice_id, result)


def _sync_all(db: Session, *conditions: Any) -> list[int]:
    query = select(TaxInvoice.id).where(TaxInvoice.status == m.ISSUING, *conditions).order_by(TaxInvoice.id)
    done = []
    for invoice_id in db.execute(query).scalars().all():
        try:
            if sync_tax_invoice(db, invoice_id).status != m.ISSUING:
                done.append(invoice_id)
        except HTTPException as e:
            logger.error("tax invoice sync failed: invoice=%s %s", invoice_id, e.detail)
        db.rollback()
    return done


def sync_issuing_invoices(db: Session) -> list[int]:
    """발행 중인 계산서를 모두 확인하고, 결과가 정해진 계산서 id를 돌려준다."""
    return _sync_all(db)


def handle_bolta_webhook(db: Session, payload: dict) -> Optional[TaxInvoice]:
    """발행 결과 이벤트를 반영한다. 우리 계산서가 아니면 None."""
    event, data = payload.get("eventType"), payload.get("data")
    if event not in ("TAX_INVOICE_ISSUANCE_SUCCESS", "TAX_INVOICE_ISSUANCE_FAILURE"):
        return None
    key = data.get("issuanceKey") if isinstance(data, dict) else None
    if not isinstance(key, str):
        raise HTTPException(status_code=400, detail="issuanceKey가 필요합니다")

    def find() -> Optional[TaxInvoice]:
        return db.query(TaxInvoice).filter(TaxInvoice.provider_key == key).first()

    invoice = find()
    if invoice is None:
        # 발행 응답을 받지 못해 키를 모르는 요청의 결과일 수 있다. 이벤트에는 우리 요청 번호가 없다
        _sync_all(db, TaxInvoice.provider_key.is_(None))
        invoice = find()
    if invoice is None:
        logger.warning("bolta webhook for unknown invoice: %s", event)
        return None
    if event == "TAX_INVOICE_ISSUANCE_SUCCESS":
        return sync_tax_invoice(db, invoice.id)  # 승인번호는 이벤트에 없어 조회한다. 실패하면 5xx로 재전송을 받는다
    cause = data.get("cause")
    cause = cause if isinstance(cause, dict) else {}
    message = " ".join(str(part) for part in (cause.get("message"), cause.get("code") and f"({cause['code']})") if part)
    return _apply_result(db, invoice.id, InvoiceResult(m.FAILED, message=message or "세금계산서를 발행하지 못했습니다"))
