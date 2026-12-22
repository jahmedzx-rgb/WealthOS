from decimal import Decimal

from sqlalchemy.orm import Session

from app.investing.models.position import Position
from app.investing.models.security import Security
from app.investing.services.option_contract import (
    OPTION_CONTRACT_MULTIPLIER,
    option_contract_details,
)


def cash_secured_put_collateral(
    db: Session,
    portfolio_id: int,
    *,
    exclude_security_id: int | None = None,
) -> Decimal:
    """Return cash blocked by open short-put contracts in a portfolio."""
    rows = (
        db.query(Position, Security)
        .join(Security, Security.id == Position.security_id)
        .filter(
            Position.portfolio_id == portfolio_id,
            Position.quantity < 0,
            Security.security_type == "OPTION",
        )
        .all()
    )
    collateral = Decimal("0")
    for position, security in rows:
        if exclude_security_id is not None and security.id == exclude_security_id:
            continue
        details = option_contract_details(security.symbol)
        if details is None or details[1] != "PUT":
            continue
        collateral += abs(position.quantity) * details[2] * OPTION_CONTRACT_MULTIPLIER
    return collateral


def available_portfolio_cash(db: Session, portfolio_id: int, cash_balance: Decimal) -> Decimal:
    return cash_balance - cash_secured_put_collateral(db, portfolio_id)
