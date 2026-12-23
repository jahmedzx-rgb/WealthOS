from datetime import UTC, datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.core.models.user import User
from app.investing.services.distribution_tracking_service import DistributionTrackingService
from app.investing.services.hosted_market_refresh_service import HostedMarketRefreshService


RIYADH = timezone(timedelta(hours=3), name="Asia/Riyadh")


def _riyadh_day(value: datetime):
    aware = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return aware.astimezone(RIYADH).date()


class DailyRefreshService:
    """Refresh hosted investment data on the user's first opening each Riyadh day."""

    def __init__(self, db: Session, user_id: int):
        self.db = db
        self.user_id = user_id

    def run(self) -> dict:
        now = datetime.now(UTC)
        user = self.db.get(User, self.user_id)
        if user is None or not user.is_active:
            raise ValueError("Active user not found.")
        if user.last_daily_refresh_at is not None and _riyadh_day(user.last_daily_refresh_at) == _riyadh_day(now):
            return {
                "refreshed": False,
                "last_refreshed_at": user.last_daily_refresh_at,
                "reason": "already_refreshed_today",
            }
        market_result = HostedMarketRefreshService(self.db, self.user_id).sync()
        distribution_result = DistributionTrackingService(self.db, self.user_id).sync()
        user = self.db.get(User, self.user_id)
        user.last_daily_refresh_at = now
        self.db.commit()
        return {
            "refreshed": True,
            "last_refreshed_at": now,
            "market_prices": market_result,
            "distributions": distribution_result,
        }
