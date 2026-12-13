import asyncio
import logging
from datetime import date

from sqlalchemy import text

from app.core.models.user import User
from app.database.engine import SessionLocal
from app.investing.services.distribution_tracking_service import DistributionTrackingService


logger = logging.getLogger(__name__)
SYNC_INTERVAL_SECONDS = 6 * 60 * 60
POSTGRES_LOCK_KEY = 8_175_204_026


def sync_active_users() -> None:
    """Discover and post distributions on Render without relying on a browser session."""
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
                    result = DistributionTrackingService(db, user_id).sync()
                    # Reconcile exact broker-SMS receipts after provider
                    # discovery. This runs on Render at startup and every six
                    # hours, so the dashboard no longer depends on a browser
                    # visit or a manual confirmation button.
                    from app.api.v1.mobile_bridge import post_confirmed_distributions
                    receipts = post_confirmed_distributions(
                        since=date(2026, 11, 1), db=db, user=user,
                    ) if user is not None else {"posted": 0, "skipped": 0}
                    logger.info(
                        "Distribution synchronization completed for user %s: %s; SMS receipts: %s",
                        user_id, result, receipts,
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
