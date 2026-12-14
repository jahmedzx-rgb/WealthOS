import asyncio
import logging
from datetime import UTC, date, datetime

from sqlalchemy import text

from app.core.models.user import User
from app.database.engine import SessionLocal
from app.investing.services.distribution_tracking_service import DistributionTrackingService
from app.investing.services.hosted_market_refresh_service import HostedMarketRefreshService


logger = logging.getLogger(__name__)
SYNC_INTERVAL_SECONDS = 6 * 60 * 60
POSTGRES_LOCK_KEY = 8_175_204_026


def sync_active_users() -> None:
    """Refresh hosted investment data without relying on a browser session."""
    with SessionLocal() as db:
        is_postgres = db.bind is not None and db.bind.dialect.name == "postgresql"
        lock_acquired = True
        if is_postgres:
            lock_acquired = bool(
                db.execute(
                    text("SELECT pg_try_advisory_lock(:lock_key)"),
                    {"lock_key": POSTGRES_LOCK_KEY},
                ).scalar()
            )
        if not lock_acquired:
            logger.info("Distribution synchronization is already running on another instance")
            return

        try:
            user_ids = [
                user_id
                for (user_id,) in db.query(User.id).filter(User.is_active.is_(True)).all()
            ]
            for user_id in user_ids:
                try:
                    user = db.get(User, user_id)
                    # Refresh market quotes first so portfolio values are current
                    # even when the durable SMS repair pass has a large backlog.
                    market_result = HostedMarketRefreshService(db, user_id).sync()
                    logger.info(
                        "Market price synchronization completed for user %s: %s",
                        user_id,
                        market_result,
                    )
                    # Restore review operations from the durable mobile-message
                    # archive when a user removes imported Library documents.
                    # The repair is oldest-first, scoped to the approved
                    # November backfill, and idempotent because linked messages
                    # are never selected again.
                    from app.api.v1.mobile_bridge import (
                        post_confirmed_distributions,
                        refresh_incomplete_mobile_operations,
                        reparse_unlinked_mobile_messages,
                    )
                    reparsed = reparse_unlinked_mobile_messages(
                        db=db,
                        user=user,
                        since=date(2026, 11, 1),
                        limit=5000,
                    ) if user is not None else {"checked": 0, "reparsed": 0}
                    refreshed = refresh_incomplete_mobile_operations(
                        db=db,
                        user=user,
                        since=date(2026, 11, 1),
                        limit=5000,
                    ) if user is not None else {"checked": 0, "refreshed": 0}
                    result = DistributionTrackingService(db, user_id).sync()
                    # Reconcile exact broker-SMS receipts after provider
                    # discovery. This runs on Render at startup and every six
                    # hours, so the dashboard no longer depends on a browser
                    # visit or a manual confirmation button.
                    receipts = post_confirmed_distributions(
                        since=date(2026, 11, 1), db=db, user=user,
                    ) if user is not None else {"posted": 0, "skipped": 0}
                    if user is not None:
                        user.last_daily_refresh_at = datetime.now(UTC)
                        db.commit()
                    logger.info(
                        "Investment synchronization completed for user %s: market prices: %s; distributions: %s; SMS reparse: %s; incomplete SMS refresh: %s; SMS receipts: %s",
                        user_id, market_result, result, reparsed, refreshed, receipts,
                    )
                except Exception:
                    db.rollback()
                    logger.exception("Distribution synchronization failed for user %s", user_id)
        finally:
            if is_postgres:
                db.execute(
                    text("SELECT pg_advisory_unlock(:lock_key)"),
                    {"lock_key": POSTGRES_LOCK_KEY},
                )


async def distribution_sync_loop() -> None:
    """Run once after startup and then every six hours on the hosted service."""
    while True:
        try:
            await asyncio.to_thread(sync_active_users)
        except Exception:
            logger.exception("Scheduled distribution synchronization failed")
        await asyncio.sleep(SYNC_INTERVAL_SECONDS)
