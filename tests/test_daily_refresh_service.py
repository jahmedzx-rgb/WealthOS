from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.database.model_registry  # noqa: F401
from app.core.models.user import User
from app.database.base import Base
from app.investing.services.daily_refresh_service import DailyRefreshService
from app.investing.services.distribution_tracking_service import DistributionTrackingService


def make_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def test_daily_refresh_runs_once_per_riyadh_day(monkeypatch):
    db = make_db()
    user = User(email="daily@example.com", full_name="Daily Refresh", is_active=True)
    db.add(user)
    db.commit()
    calls = []

    def sync(_service):
        calls.append("sync")
        return {"positions_checked": 2, "created": 1}

    monkeypatch.setattr(DistributionTrackingService, "sync", sync)

    first = DailyRefreshService(db, user.id).run()
    second = DailyRefreshService(db, user.id).run()

    assert first["refreshed"] is True
    assert second == {
        "refreshed": False,
        "last_refreshed_at": db.get(User, user.id).last_daily_refresh_at,
        "reason": "already_refreshed_today",
    }
    assert calls == ["sync"]
