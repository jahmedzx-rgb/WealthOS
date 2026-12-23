from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.database.model_registry  # noqa: F401
from app.core.models.user import User
from app.database.base import Base
from app.investing.services.daily_refresh_service import DailyRefreshService
from app.investing.services.distribution_tracking_service import DistributionTrackingService
from app.investing.services.hosted_market_refresh_service import HostedMarketRefreshService


def make_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def test_hosted_refresh_runs_on_first_opening_per_riyadh_day(monkeypatch):
    db = make_db()
    user = User(email="daily@example.com", full_name="Daily Refresh", is_active=True)
    db.add(user)
    db.commit()
    calls = []

    def sync_market(_service):
        calls.append("market")
        return {"positions_checked": 3, "updated_count": 3, "failed_count": 0}

    def sync_distributions(_service):
        calls.append("distributions")
        return {"positions_checked": 2, "created": 1}

    monkeypatch.setattr(HostedMarketRefreshService, "sync", sync_market)
    monkeypatch.setattr(DistributionTrackingService, "sync", sync_distributions)

    first = DailyRefreshService(db, user.id).run()
    second = DailyRefreshService(db, user.id).run()

    assert first["refreshed"] is True
    assert second == {
        "refreshed": False,
        "last_refreshed_at": db.get(User, user.id).last_daily_refresh_at,
        "reason": "already_refreshed_today",
    }
    assert first["market_prices"] == {"positions_checked": 3, "updated_count": 3, "failed_count": 0}
    assert first["distributions"] == {"positions_checked": 2, "created": 1}
    assert calls == ["market", "distributions"]
