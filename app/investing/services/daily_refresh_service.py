from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.core.models.user import User
from app.investing.services.distribution_tracking_service import DistributionTrackingService
from app.investing.services.hosted_market_refresh_service import HostedMarketRefreshService


class DailyRefreshService:
    """Refresh hosted investment data for each authenticated app opening."""

    def __init__(self, db: Session, user_id: int):
        self.db = db
        self.user_id = user_id

    def run(self) -> dict:
        now = datetime.now(UTC)
        user = self.db.get(User, self.user_id)
        if user is None or not user.is_active:
            raise ValueError("Active user not found.")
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
