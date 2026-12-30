import re

from sqlalchemy import inspect
from sqlalchemy.orm import Session

from app.core.models.entity import Entity
from app.investing.models.portfolio import Portfolio


_NATIVE_PORTFOLIO_REFERENCE = re.compile(
    r"(?:portfolio:(\d+):(?:security:\d+(?:·trade-correction:\d+)?|high-yield:[^:]+)"
    r"|opening-portfolio(?:-adjustment)?:(\d+))"
)


def portfolio_journal_currencies(db: Session, user_id: int) -> dict[int, str]:
    if not all(inspect(db.get_bind()).has_table(model.__tablename__) for model in (Portfolio, Entity)):
        return {}
    portfolios = db.query(Portfolio).join(Entity, Portfolio.entity_id == Entity.id).filter(Entity.user_id == user_id)
    return {portfolio.id: portfolio.base_currency.code for portfolio in portfolios}


def native_portfolio_journal_currency(reference: str, currencies: dict[int, str]) -> str | None:
    match = _NATIVE_PORTFOLIO_REFERENCE.fullmatch(reference)
    return currencies.get(int(match[1] or match[2])) if match else None
