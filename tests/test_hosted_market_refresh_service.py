from decimal import Decimal
from unittest.mock import Mock

from app.investing.services.hosted_market_refresh_service import HostedMarketRefreshService
from app.investing.services.market_price_updater import MarketPriceUpdater


def test_hosted_market_refresh_updates_every_held_security(monkeypatch):
    db = Mock()
    service = HostedMarketRefreshService(db, user_id=7)
    monkeypatch.setattr(service, "_held_security_ids", lambda: [11, 12])
    monkeypatch.setattr(service, "_provider", lambda: Mock())

    updater = Mock()
    updater.update_securities.return_value = (
        [Mock(security_id=11, price=Decimal("25.50"))],
        [12],
    )
    updater.last_failure_messages = {12: "Quote unavailable."}
    monkeypatch.setattr(
        "app.investing.services.hosted_market_refresh_service.MarketPriceUpdater",
        lambda _db, _provider: updater,
    )
    failed_security = Mock(id=12, symbol="MISS")
    db.query.return_value.filter.return_value.all.return_value = [failed_security]

    result = service.sync()

    updater.update_securities.assert_called_once_with([11, 12])
    assert result == {
        "positions_checked": 2,
        "updated_count": 1,
        "failed_count": 1,
        "failed_security_ids": [12],
        "failed_quotes": [
            {"security_id": 12, "symbol": "MISS", "message": "Quote unavailable."}
        ],
    }


def test_hosted_market_refresh_skips_provider_when_there_are_no_positions(monkeypatch):
    service = HostedMarketRefreshService(Mock(), user_id=7)
    monkeypatch.setattr(service, "_held_security_ids", lambda: [])
    provider = Mock()
    monkeypatch.setattr(service, "_provider", provider)

    assert service.sync() == {
        "positions_checked": 0,
        "updated_count": 0,
        "failed_count": 0,
        "failed_security_ids": [],
        "failed_quotes": [],
    }
    provider.assert_not_called()
