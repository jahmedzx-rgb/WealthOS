from sqlalchemy.orm import Session

from app.core.models.entity import Entity
from app.core.settings import settings
from app.investing.models.portfolio import Portfolio
from app.investing.models.position import Position
from app.investing.models.security import Security
from app.investing.services.market_price_provider import (
    FallbackMarketPriceProvider,
    MarketPriceProviderRouter,
    SahmkMarketPriceProvider,
    YahooMarketPriceProvider,
    create_market_price_provider,
)
from app.investing.services.market_price_updater import MarketPriceUpdater


class HostedMarketRefreshService:
    """Refresh quotes for the user's open positions on the hosted service."""

    def __init__(self, db: Session, user_id: int):
        self.db = db
        self.user_id = user_id

    @staticmethod
    def _provider():
        provider = create_market_price_provider(
            provider_name=settings.MARKET_PRICE_PROVIDER,
            fallback_provider_name=(
                settings.MARKET_PRICE_FALLBACK_PROVIDER
                or ("alpha_vantage" if settings.ALPHA_VANTAGE_API_KEY else None)
            ),
            alpha_vantage_api_key=settings.ALPHA_VANTAGE_API_KEY,
            timeout_seconds=settings.MARKET_PRICE_REQUEST_TIMEOUT_SECONDS,
            request_interval_seconds=settings.MARKET_PRICE_REQUEST_INTERVAL_SECONDS,
        )
        if settings.SAHMK_API_KEY:
            provider = MarketPriceProviderRouter(
                default=provider,
                saudi=FallbackMarketPriceProvider(
                    SahmkMarketPriceProvider(
                        settings.SAHMK_API_KEY,
                        settings.MARKET_PRICE_REQUEST_TIMEOUT_SECONDS,
                    ),
                    YahooMarketPriceProvider(settings.MARKET_PRICE_REQUEST_TIMEOUT_SECONDS),
                ),
            )
        return provider

    def _held_security_ids(self) -> list[int]:
        return [
            security_id
            for (security_id,) in (
                self.db.query(Position.security_id)
                .join(Portfolio, Position.portfolio_id == Portfolio.id)
                .join(Entity, Portfolio.entity_id == Entity.id)
                .join(Security, Position.security_id == Security.id)
                .filter(
                    Entity.user_id == self.user_id,
                    Portfolio.is_active.is_(True),
                    Security.is_active.is_(True),
                    Position.quantity != 0,
                )
                .distinct()
                .order_by(Position.security_id)
                .all()
            )
        ]

    def sync(self) -> dict:
        security_ids = self._held_security_ids()
        if not security_ids:
            return {
                "positions_checked": 0,
                "updated_count": 0,
                "failed_count": 0,
                "failed_security_ids": [],
                "failed_quotes": [],
            }

        updater = MarketPriceUpdater(self.db, self._provider())
        market_prices, failed_security_ids = updater.update_securities(security_ids)
        symbols = {
            security.id: security.symbol
            for security in self.db.query(Security).filter(Security.id.in_(failed_security_ids)).all()
        }
        return {
            "positions_checked": len(security_ids),
            "updated_count": len(market_prices),
            "failed_count": len(failed_security_ids),
            "failed_security_ids": failed_security_ids,
            "failed_quotes": [
                {
                    "security_id": security_id,
                    "symbol": symbols.get(security_id, str(security_id)),
                    "message": updater.last_failure_messages.get(
                        security_id,
                        "Market price update failed.",
                    ),
                }
                for security_id in failed_security_ids
            ],
        }
