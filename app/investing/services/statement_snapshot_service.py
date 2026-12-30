from calendar import monthrange
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.models.entity import Entity
from app.investing.models.portfolio import Portfolio
from app.investing.models.portfolio_valuation_snapshot import PortfolioValuationSnapshot
from app.investing.models.security import Security


class StatementHolding(BaseModel):
    symbol: str = Field(min_length=1, max_length=25, pattern=r"^[A-Za-z0-9.\-]+$")
    name: str | None = Field(default=None, min_length=1, max_length=200)
    quantity: Decimal = Field(gt=0, max_digits=20, decimal_places=6)
    total_cost: Decimal = Field(ge=0, max_digits=20, decimal_places=2)
    market_price: Decimal = Field(ge=0, max_digits=20, decimal_places=6)
    market_value: Decimal = Field(ge=0, max_digits=20, decimal_places=2)


class StatementClosing(BaseModel):
    portfolio_id: int = Field(gt=0)
    date: date
    cash_balance: Decimal = Field(max_digits=20, decimal_places=2)
    expected_cost: Decimal = Field(ge=0, max_digits=20, decimal_places=2)
    expected_market: Decimal = Field(ge=0, max_digits=20, decimal_places=2)
    positions: list[StatementHolding] = Field(max_length=250)


def save_statement_snapshots(db: Session, user_id: int, closings: list[StatementClosing]) -> list[dict]:
    """Store verified historical closing balances without creating postings or changing holdings."""
    ids = {closing.portfolio_id for closing in closings}
    portfolios = {portfolio.id: portfolio for portfolio in (
        db.query(Portfolio).join(Entity).filter(Entity.user_id == user_id, Portfolio.id.in_(ids))
        .order_by(Portfolio.id).with_for_update(of=Portfolio).all()
    )}
    if portfolios.keys() != ids:
        raise ValueError("A portfolio in the file was not found.")
    today = datetime.now(timezone(timedelta(hours=3))).date()
    dates = {(row.portfolio_id, row.date) for row in closings}
    if len(dates) != len(closings):
        raise ValueError("Provide only one closing per portfolio and date.")
    symbols = {item.symbol.upper() for row in closings for item in row.positions}
    securities = {(item.symbol.upper(), item.currency_code): item for item in (
        db.query(Security).filter(Security.symbol.in_(symbols)).order_by(Security.id).all()
    )}
    result = []
    for row in closings:
        day = row.date
        if day >= today or day.day != monthrange(day.year, day.month)[1]:
            raise ValueError("Use a past month-end date.")
        portfolio = portfolios[row.portfolio_id]
        cost = sum((item.total_cost for item in row.positions), Decimal(0))
        market = sum((item.market_value for item in row.positions), Decimal(0))
        if cost != row.expected_cost or market != row.expected_market:
            raise ValueError(f"{day}: holding totals differ from the statement.")
        if len({item.symbol.upper() for item in row.positions}) != len(row.positions):
            raise ValueError(f"{day}: duplicate security in the statement.")
        positions = []
        for holding in sorted(row.positions, key=lambda value: value.symbol.upper()):
            symbol = holding.symbol.upper()
            currency = portfolio.base_currency.code
            security = securities.get((symbol, currency))
            if security is not None and security.security_type == "OPTION":
                raise ValueError(f"{day}: option positions are not supported by this statement format.")
            positions.append({
                "portfolio_id": portfolio.id, "portfolio_name": portfolio.name,
                "security_id": security.id if security else None, "symbol": symbol,
                "name": security.name if security else (holding.name or symbol),
                "security_type": security.security_type if security else "STOCK", "currency_code": currency,
                "quantity": float(holding.quantity), "average_cost": float(holding.total_cost / holding.quantity),
                "total_cost": float(holding.total_cost), "total_cost_base": float(holding.total_cost),
                "market_price": float(holding.market_price), "market_price_date": day.isoformat(),
                "market_value": float(holding.market_value), "market_value_base": float(holding.market_value),
                "unrealized_pl": float(holding.market_value - holding.total_cost),
                "unrealized_pl_base": float(holding.market_value - holding.total_cost),
            })
        snapshot = db.query(PortfolioValuationSnapshot).filter_by(
            user_id=user_id, portfolio_id=portfolio.id, valuation_date=day,
        ).with_for_update().one_or_none()
        stored = {"positions": positions, "cash_balance": str(row.cash_balance.quantize(Decimal("0.01")))}
        if snapshot is None:
            snapshot = PortfolioValuationSnapshot(user_id=user_id, portfolio_id=portfolio.id, valuation_date=day)
            db.add(snapshot)
        if snapshot.positions_snapshot != stored or not snapshot.is_month_end:
            snapshot.positions_snapshot = stored
            snapshot.historical_portfolio_ids = [portfolio.id]
            snapshot.positions_as_of_date = day
            snapshot.positions_complete = True
            snapshot.is_month_end = True
            snapshot.total_cost = cost
            snapshot.market_value = market
            snapshot.total_return = market - cost
            snapshot.recorded_at = datetime.now(UTC)
        result.append({"portfolio_id": portfolio.id, "date": day, "cash_balance": row.cash_balance,
                       "market_value": market, "total_cost": cost, "positions": len(positions)})
    db.commit()
    return result
