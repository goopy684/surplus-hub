"""기한이 지난 결제를 자동 구매확정하고, 지급 중인 정산과 발행 중인 세금계산서의 결과를 확인하는 주기 작업.

워커마다 하나씩 돌지만 대상 행을 잠그고 상태를 다시 확인하므로 같은 결제를 두 번 확정하지 않는다.
"""

import asyncio
import logging
from contextlib import suppress
from datetime import datetime, timezone
from typing import Optional

from app.core.config import settings
from app.db.session import SessionLocal
from app.services.payment_service import auto_confirm_due_payments, sync_paying_settlements
from app.services.tax_invoice_service import sync_issuing_invoices

logger = logging.getLogger(__name__)


def run_once() -> list[int]:
    db = SessionLocal()
    try:
        ids = auto_confirm_due_payments(db, datetime.now(timezone.utc))
        if ids:
            logger.info("auto-confirmed payments: %s", ids)
        paid = sync_paying_settlements(db)
        if paid:
            logger.info("payout results applied: settlements %s", paid)
        issued = sync_issuing_invoices(db)
        if issued:
            logger.info("tax invoice results applied: invoices %s", issued)
        return ids
    finally:
        db.close()


async def _loop(interval_seconds: float) -> None:
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            await asyncio.to_thread(run_once)
        except Exception:
            logger.exception("auto-confirm run failed; retrying on the next interval")


def start() -> Optional[asyncio.Task]:
    if settings.AUTO_CONFIRM_INTERVAL_MINUTES <= 0:
        return None
    return asyncio.create_task(_loop(settings.AUTO_CONFIRM_INTERVAL_MINUTES * 60))


async def stop(task: Optional[asyncio.Task]) -> None:
    if task is None:
        return
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task
