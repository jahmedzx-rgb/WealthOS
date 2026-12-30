from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import BaseModel, Field
from datetime import datetime
from sqlalchemy.orm import Session
from decimal import Decimal

from app.database.engine import get_db
from app.investing.application.portfolio_engine import PortfolioEngine
from app.investing.services.portfolio_service import (
    PortfolioService,
)
from app.investing.services.portfolio_history_service import PortfolioHistoryService
from app.investing.services.exchange_rate_service import ExchangeRateService
from app.api.v1.account import current_user
from app.core.models.user import User
from app.core.models.currency import Currency
from app.investing.models.trade import Trade
from app.investing.models.position import Position
from app.investing.models.security import Security
from app.investing.services.opening_portfolio_service import OpeningPortfolioService
from app.accounting.models.journal_entry import JournalEntry
from app.accounting.schemas.journal import JournalLineInput
from app.accounting.services.account_resolver import AccountResolver
from app.accounting.services.ledger_service import LedgerService
from app.investing.services.option_collateral import cash_secured_put_collateral
from app.accounting.services.investment_account_resolver import InvestmentAccountResolver
from app.investing.services.market_price_service import MarketPriceService
from app.investing.services.option_contract import contract_multiplier
from app.investing.services.statement_snapshot_service import StatementClosing, save_statement_snapshots


router = APIRouter()


class PortfolioCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    broker_id: int = Field(gt=0)
    portfolio_number: str = Field(min_length=2, max_length=80)
    iban: str | None = Field(default=None, max_length=80)
    description: str | None = Field(default=None, max_length=255)
    currency_code: str | None = Field(default=None, min_length=3, max_length=3)


class PortfolioCurrencyUpdateRequest(BaseModel):
    currency_code: str = Field(min_length=3, max_length=3)


class PortfolioUpdateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    portfolio_number: str | None = Field(default=None, min_length=2, max_length=80)
    iban: str | None = Field(default=None, max_length=80)
    currency_code: str = Field(min_length=3, max_length=3)


class PositionUpdateRequest(BaseModel):
    fair_value: Decimal | None = Field(default=None, gt=0)
    distribution_frequency: str | None = Field(default=None, pattern="^(WEEKLY|MONTHLY|QUARTERLY|SEMI_ANNUAL|ANNUAL|IRREGULAR)$")


class OpeningPositionRequest(BaseModel):
    security_id: int = Field(gt=0)
    quantity: Decimal
    total_cost: Decimal
    market_price: Decimal = Field(gt=0)


class OpeningPortfolioRequest(BaseModel):
    cash_balance: Decimal = Field(default=Decimal("0"), ge=0)
    as_of_date: datetime
    positions: list[OpeningPositionRequest] = Field(min_length=1)


class ReinvestedDistributionRequest(BaseModel):
    security_id: int = Field(gt=0)
    amount: Decimal = Field(gt=0)
    transaction_date: datetime


class HistoricalPositionAdjustmentRequest(BaseModel):
    security_id: int = Field(gt=0)
    quantity_delta: Decimal
    total_cost_delta: Decimal
    market_price: Decimal = Field(gt=0)
    as_of_date: datetime
    source_key: str = Field(min_length=3, max_length=80, pattern=r"^[A-Za-z0-9._-]+$")
    reason: str = Field(min_length=3, max_length=255)


class InKindRewardItem(BaseModel):
    security_id: int = Field(gt=0)
    quantity: Decimal = Field(gt=0)
    unit_cost: Decimal = Field(gt=0)
    allocated_cost: Decimal | None = Field(default=None, gt=0)


class InKindRewardRequest(BaseModel):
    items: list[InKindRewardItem] = Field(min_length=1, max_length=25)
    transaction_date: datetime
    source_key: str = Field(min_length=3, max_length=80, pattern=r"^[A-Za-z0-9._-]+$")
    description: str = Field(min_length=3, max_length=255)
    source_amount: Decimal | None = Field(default=None, gt=0)
    source_currency_code: str | None = Field(default=None, min_length=3, max_length=3)


def _consolidated_summary(db: Session, user_id: int):
    portfolios = PortfolioService(db).list(user_id)
    portfolio_ids = [portfolio.id for portfolio in portfolios]
    position_models = (
        db.query(Position)
        .filter(Position.portfolio_id.in_(portfolio_ids), Position.quantity != 0)
        .order_by(Position.portfolio_id, Position.security_id)
        .all()
        if portfolio_ids else []
    )
    engine = PortfolioEngine(db)
    positions = engine._build_positions(position_models, "SAR")
    for model, position in zip(position_models, positions, strict=True):
        position["portfolio_id"] = model.portfolio_id
    positions = engine.portfolio_allocation_service.calculate(positions)
    totals = engine._calculate_totals(positions)
    allocation_summary = engine._build_allocation_summary(positions)
    percentage = totals["total_return_percentage"] * Decimal("100")
    exchange_rates = ExchangeRateService()
    cash_balance = sum(
        (exchange_rates.convert(portfolio.cash_balance, portfolio.base_currency.code, "SAR") for portfolio in portfolios),
        Decimal("0"),
    )
    return {
        "portfolio": {"id": 0, "code": "CONSOLIDATED", "name": "All Investments", "base_currency_id": None, "base_currency_code": "SAR", "cash_balance": cash_balance},
        "summary": {"positions_count": len(positions), **totals,
                    "unrealized_pl_percentage": percentage, "total_return_percentage": percentage},
        "allocation_summary": allocation_summary,
        "positions": positions,
    }


@router.get("/portfolios")
def list_portfolios(
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    service = PortfolioService(db)

    portfolios = service.list(user.id)

    response = []
    for portfolio in portfolios:
        reserved_cash = cash_secured_put_collateral(db, portfolio.id)
        response.append({
            "id": portfolio.id,
            "name": portfolio.name,
            "broker_id": portfolio.broker_id,
            "broker_name": portfolio.broker.name if portfolio.broker else None,
            "portfolio_number_last4": portfolio.portfolio_number[-4:] if portfolio.portfolio_number else None,
            "iban_last4": portfolio.account_identifier[-4:] if portfolio.account_identifier else None,
            "cash_balance": portfolio.cash_balance,
            "reserved_cash": reserved_cash,
            "available_cash": portfolio.cash_balance - reserved_cash,
            "base_currency_code": portfolio.base_currency.code,
        })
    return response


@router.post("/portfolios/statement-snapshots")
def import_statement_snapshots(
    closings: list[StatementClosing] = Body(min_length=1, max_length=48),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    try:
        return save_statement_snapshots(db, user.id, closings)
    except ValueError as error:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.post("/portfolios", status_code=201)
def create_portfolio(
    request: PortfolioCreateRequest,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    try:
        portfolio = PortfolioService(db).create(user_id=user.id, name=request.name, broker_id=request.broker_id, portfolio_number=request.portfolio_number, iban=request.iban, description=request.description, currency_code=request.currency_code)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return {"id": portfolio.id, "name": portfolio.name, "broker_id": portfolio.broker_id, "broker_name": portfolio.broker.name if portfolio.broker else None, "portfolio_number_last4": portfolio.portfolio_number[-4:] if portfolio.portfolio_number else None, "iban_last4": portfolio.account_identifier[-4:] if portfolio.account_identifier else None, "cash_balance": portfolio.cash_balance, "base_currency_code": portfolio.base_currency.code}


@router.post("/portfolios/{portfolio_id}/opening-balance", status_code=201)
def record_opening_portfolio_balance(portfolio_id: int, request: OpeningPortfolioRequest, db: Session = Depends(get_db), user: User = Depends(current_user)):
    try:
        portfolio, positions, entry = OpeningPortfolioService(db, user.id).record(
            portfolio_id=portfolio_id,
            cash_balance=request.cash_balance,
            positions=[item.model_dump() for item in request.positions],
            as_of_date=request.as_of_date,
        )
    except ValueError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(error)) from error
    return {"portfolio_id": portfolio.id, "positions_count": len(positions), "cash_balance": portfolio.cash_balance, "journal_entry_id": entry.id}


@router.post("/portfolios/{portfolio_id}/reinvested-distributions", status_code=201)
def record_historical_reinvested_distribution(portfolio_id: int, request: ReinvestedDistributionRequest, db: Session = Depends(get_db), user: User = Depends(current_user)):
    portfolio = PortfolioService(db).get(portfolio_id, user.id)
    position = db.query(Position).filter(Position.portfolio_id == portfolio.id, Position.security_id == request.security_id).first()
    security = db.query(Security).filter(Security.id == request.security_id, Security.is_active.is_(True)).first()
    if position is None or security is None:
        raise HTTPException(status_code=404, detail="The selected fund is not held in this portfolio.")
    date_key = request.transaction_date.date().isoformat()
    reference = f"{security.symbol} · reinvested-distribution:{portfolio.id}:{date_key}"
    if db.query(JournalEntry.id).filter(JournalEntry.user_id == user.id, JournalEntry.related_reference == reference).first():
        raise HTTPException(status_code=409, detail="This reinvested distribution is already recorded.")
    accounts = AccountResolver(db)
    entry = LedgerService(db).post(
        user_id=user.id,
        description=f"Reinvested distribution · {security.name}",
        transaction_date=request.transaction_date,
        lines=[
            JournalLineInput(account_id=accounts.get_by_code(3150).id, debit=request.amount),
            JournalLineInput(account_id=accounts.get_by_code(4300).id, credit=request.amount),
        ],
        related_reference=reference,
    )
    db.commit()
    return {"journal_entry_id": entry.id, "portfolio_id": portfolio.id, "security_id": security.id, "amount": request.amount, "reinvested": True}


@router.post("/portfolios/{portfolio_id}/historical-position-adjustments", status_code=201)
def record_historical_position_adjustment(
    portfolio_id: int,
    request: HistoricalPositionAdjustmentRequest,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    portfolio = PortfolioService(db).get(portfolio_id, user.id)
    security = db.query(Security).filter(
        Security.id == request.security_id,
        Security.is_active.is_(True),
    ).first()
    if security is None or security.currency_code != portfolio.base_currency.code:
        raise HTTPException(status_code=422, detail="Select a valid security in the portfolio currency.")
    if request.quantity_delta == 0 or request.total_cost_delta == 0:
        raise HTTPException(status_code=422, detail="Quantity and historical cost adjustments must be non-zero.")

    reference = (
        f"historical-position-adjustment:{portfolio.id}:{security.id}:"
        f"{request.source_key}"
    )
    existing_entry = db.query(JournalEntry).filter(
        JournalEntry.user_id == user.id,
        JournalEntry.related_reference == reference,
    ).first()
    if existing_entry is not None:
        raise HTTPException(status_code=409, detail="This historical position adjustment is already recorded.")

    position = db.query(Position).filter(
        Position.portfolio_id == portfolio.id,
        Position.security_id == security.id,
    ).with_for_update().first()
    multiplier = contract_multiplier(security.security_type)
    old_quantity = Decimal("0") if position is None else position.quantity
    old_cost = Decimal("0") if position is None else position.quantity * position.average_cost * multiplier
    new_quantity = old_quantity + request.quantity_delta
    new_cost = old_cost + request.total_cost_delta
    if new_quantity == 0 or new_cost == 0 or (new_quantity > 0) != (new_cost > 0):
        raise HTTPException(status_code=422, detail="The adjustment would create an invalid position balance.")
    if security.security_type != "OPTION" and new_quantity < 0:
        raise HTTPException(status_code=422, detail="A non-option position cannot become negative.")

    if position is None:
        position = Position(portfolio_id=portfolio.id, security_id=security.id)
        db.add(position)
    position.quantity = new_quantity
    position.average_cost = new_cost / new_quantity / multiplier
    MarketPriceService(db).record(security.id, request.market_price, request.as_of_date)

    investment = InvestmentAccountResolver(db).resolve(security)
    opening_equity = AccountResolver(db).get_by_code(3150)
    amount = abs(request.total_cost_delta)
    lines = (
        [JournalLineInput(account_id=investment.id, debit=amount), JournalLineInput(account_id=opening_equity.id, credit=amount)]
        if request.total_cost_delta > 0
        else [JournalLineInput(account_id=opening_equity.id, debit=amount), JournalLineInput(account_id=investment.id, credit=amount)]
    )
    entry = LedgerService(db).post(
        user_id=user.id,
        description=f"Historical position adjustment · {security.name} · {request.reason.strip()}",
        transaction_date=request.as_of_date,
        lines=lines,
        related_reference=reference,
    )
    db.commit()
    db.refresh(position)
    return {
        "portfolio_id": portfolio.id,
        "security_id": security.id,
        "quantity": position.quantity,
        "average_cost": position.average_cost,
        "journal_entry_id": entry.id,
    }


@router.post("/portfolios/{portfolio_id}/in-kind-rewards", status_code=201)
def record_in_kind_reward(
    portfolio_id: int,
    request: InKindRewardRequest,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    """Record securities awarded without moving brokerage cash."""
    portfolio = PortfolioService(db).get(portfolio_id, user.id)
    reference = f"in-kind-reward:{portfolio.id}:{request.source_key}"
    if (request.source_amount is None) != (request.source_currency_code is None):
        raise HTTPException(status_code=422, detail="Provide both the original reward amount and its currency.")
    if request.source_amount is not None and request.source_currency_code is not None:
        source_currency = request.source_currency_code.upper()
        if db.query(Currency.id).filter(Currency.code == source_currency).first() is None:
            raise HTTPException(status_code=422, detail="The original reward currency is not supported.")
        reference = f"{reference}:source-{source_currency}-{request.source_amount}"
    if db.query(JournalEntry.id).filter(
        JournalEntry.user_id == user.id,
        JournalEntry.related_reference == reference,
    ).first():
        raise HTTPException(status_code=409, detail="This in-kind reward is already recorded.")

    security_ids = [item.security_id for item in request.items]
    if len(security_ids) != len(set(security_ids)):
        raise HTTPException(status_code=422, detail="Each rewarded security may appear only once.")
    securities = db.query(Security).filter(
        Security.id.in_(security_ids),
        Security.is_active.is_(True),
    ).all()
    security_by_id = {security.id: security for security in securities}
    if len(security_by_id) != len(security_ids):
        raise HTTPException(status_code=404, detail="One or more rewarded securities were not found.")
    if any(security.currency_code != portfolio.base_currency.code for security in securities):
        raise HTTPException(status_code=422, detail="Every rewarded security must use the portfolio currency.")

    investment_resolver = InvestmentAccountResolver(db)
    debit_totals: dict[int, Decimal] = {}
    total_reward = Decimal("0")
    result_items = []
    for item in request.items:
        security = security_by_id[item.security_id]
        position = db.query(Position).filter(
            Position.portfolio_id == portfolio.id,
            Position.security_id == security.id,
        ).with_for_update().first()
        old_quantity = Decimal("0") if position is None else position.quantity
        old_cost = Decimal("0") if position is None else position.quantity * position.average_cost
        # The broker's displayed market quote is not necessarily the amount
        # allocated to a fractional in-kind reward.  Keep the quote for market
        # valuation, while using the explicit allocation for cost basis and
        # recognized income when the source statement provides it.
        item_cost = item.allocated_cost if item.allocated_cost is not None else item.quantity * item.unit_cost
        if position is None:
            position = Position(portfolio_id=portfolio.id, security_id=security.id)
            db.add(position)
        position.quantity = old_quantity + item.quantity
        position.average_cost = (old_cost + item_cost) / position.quantity
        MarketPriceService(db).record(security.id, item.unit_cost, request.transaction_date)

        investment_account = investment_resolver.resolve(security)
        debit_totals[investment_account.id] = debit_totals.get(investment_account.id, Decimal("0")) + item_cost
        total_reward += item_cost
        result_items.append({
            "security_id": security.id,
            "symbol": security.symbol,
            "quantity_awarded": item.quantity,
            "position_quantity": position.quantity,
            "unit_cost": item.unit_cost,
            "allocated_cost": item_cost,
        })

    income_account = AccountResolver(db).get_other_income_account()
    lines = [
        JournalLineInput(account_id=account_id, debit=amount)
        for account_id, amount in debit_totals.items()
    ]
    lines.append(JournalLineInput(account_id=income_account.id, credit=total_reward))
    entry = LedgerService(db).post(
        user_id=user.id,
        description=request.description.strip(),
        transaction_date=request.transaction_date,
        lines=lines,
        related_reference=reference,
    )
    db.commit()
    return {
        "journal_entry_id": entry.id,
        "related_reference": reference,
        "portfolio_id": portfolio.id,
        "reward_value": total_reward,
        "cash_movement": Decimal("0"),
        "items": result_items,
    }


@router.patch("/portfolios/{portfolio_id}/opening-balance")
def correct_opening_portfolio_balance(portfolio_id: int, request: OpeningPortfolioRequest, statement_close: bool = False, db: Session = Depends(get_db), user: User = Depends(current_user)):
    try:
        portfolio, entry = OpeningPortfolioService(db, user.id).correct(portfolio_id=portfolio_id,
            cash_balance=request.cash_balance, positions=[item.model_dump() for item in request.positions], as_of_date=request.as_of_date,
            statement_close=statement_close)
    except ValueError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(error)) from error
    return {"portfolio_id": portfolio.id, "cash_balance": portfolio.cash_balance, "journal_entry_id": entry.id if entry else None}


@router.patch("/portfolios/{portfolio_id}/currency")
def update_portfolio_currency(portfolio_id: int, request: PortfolioCurrencyUpdateRequest, db: Session = Depends(get_db), user: User = Depends(current_user)):
    portfolio = PortfolioService(db).get(portfolio_id, user.id)
    if portfolio.cash_balance != 0 or db.query(Trade.id).filter(Trade.portfolio_id == portfolio.id).first() is not None:
        raise HTTPException(status_code=409, detail="Settle portfolio cash and positions before changing its currency.")
    currency = db.query(Currency).filter(Currency.code == request.currency_code.upper(), Currency.is_active.is_(True)).first()
    if currency is None:
        raise HTTPException(status_code=422, detail="Select a supported portfolio currency.")
    portfolio.base_currency_id = currency.id
    db.commit()
    return {"id": portfolio.id, "base_currency_code": currency.code}


@router.patch("/portfolios/{portfolio_id}")
def update_portfolio(portfolio_id: int, request: PortfolioUpdateRequest, db: Session = Depends(get_db), user: User = Depends(current_user)):
    try:
        portfolio = PortfolioService(db).update(user_id=user.id, portfolio_id=portfolio_id, name=request.name, portfolio_number=request.portfolio_number, iban=request.iban, currency_code=request.currency_code)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return {"id": portfolio.id, "name": portfolio.name, "broker_id": portfolio.broker_id, "broker_name": portfolio.broker.name if portfolio.broker else None, "portfolio_number_last4": portfolio.portfolio_number[-4:] if portfolio.portfolio_number else None, "iban_last4": portfolio.account_identifier[-4:] if portfolio.account_identifier else None, "cash_balance": portfolio.cash_balance, "base_currency_code": portfolio.base_currency.code}


@router.delete("/portfolios/{portfolio_id}")
def remove_portfolio(portfolio_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    try:
        portfolio = PortfolioService(db).get(portfolio_id, user.id)
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    has_position = db.query(Position.id).filter(Position.portfolio_id == portfolio.id, Position.quantity > 0).first() is not None
    if portfolio.cash_balance != 0 or has_position:
        raise HTTPException(status_code=409, detail="Sell all positions and transfer all portfolio cash before removing this portfolio.")
    portfolio.is_active = False
    db.commit()
    return {"id": portfolio.id, "removed": True}


@router.get("/portfolios/consolidated/summary")
def get_consolidated_portfolio_summary(db: Session = Depends(get_db), user: User = Depends(current_user)):
    result = _consolidated_summary(db, user.id)
    PortfolioHistoryService(db).record(user.id, None, result)
    return result


@router.get("/portfolios/consolidated/performance-history")
def get_consolidated_performance_history(period: str = "YTD", db: Session = Depends(get_db), user: User = Depends(current_user)):
    normalized = period if period in {"1W", "1M", "1Y", "YTD"} else "YTD"
    return PortfolioHistoryService(db).get(user.id, None, normalized)


@router.get("/portfolios/consolidated/month-end")
def get_consolidated_month_end(year: int, month: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    if year < 2000 or not 1 <= month <= 12:
        raise HTTPException(status_code=422, detail="Select a valid month.")
    return PortfolioHistoryService(db).get_month_end(user.id, None, year, month)


@router.get("/portfolios/{portfolio_id}/summary")
def get_portfolio_summary(
    portfolio_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    try:
        PortfolioService(db).get(portfolio_id, user.id)
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    engine = PortfolioEngine(db)
    result = engine.get_summary(
        portfolio_id=portfolio_id,
    )
    PortfolioHistoryService(db).record(user.id, portfolio_id, result)
    return result


@router.get("/portfolios/{portfolio_id}/performance-history")
def get_performance_history(portfolio_id: int, period: str = "YTD", db: Session = Depends(get_db), user: User = Depends(current_user)):
    try:
        PortfolioService(db).get(portfolio_id, user.id)
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    normalized = period if period in {"1W", "1M", "1Y", "YTD"} else "YTD"
    return PortfolioHistoryService(db).get(user.id, portfolio_id, normalized)


@router.get("/portfolios/{portfolio_id}/month-end")
def get_portfolio_month_end(portfolio_id: int, year: int, month: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    if year < 2000 or not 1 <= month <= 12:
        raise HTTPException(status_code=422, detail="Select a valid month.")
    try:
        PortfolioService(db).get(portfolio_id, user.id)
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    return PortfolioHistoryService(db).get_month_end(user.id, portfolio_id, year, month)


@router.get(
    "/portfolios/{portfolio_id}/positions/{security_id}"
)
def get_position_detail(
    portfolio_id: int,
    security_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    try:
        PortfolioService(db).get(portfolio_id, user.id)
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    engine = PortfolioEngine(db)

    try:
        return engine.get_position_detail(
            portfolio_id=portfolio_id,
            security_id=security_id,
        )
    except ValueError as error:
        raise HTTPException(
            status_code=404,
            detail=str(error),
        ) from error


@router.patch("/portfolios/{portfolio_id}/positions/{security_id}")
def update_position(
    portfolio_id: int,
    security_id: int,
    request: PositionUpdateRequest,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    try:
        PortfolioService(db).get(portfolio_id, user.id)
        position = PortfolioEngine(db).position_service.get(portfolio_id, security_id)
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    if "fair_value" in request.model_fields_set:
        position.fair_value = request.fair_value
    if "distribution_frequency" in request.model_fields_set:
        position.distribution_frequency = request.distribution_frequency
    db.commit()
    db.refresh(position)
    return {"portfolio_id": portfolio_id, "security_id": security_id, "fair_value": position.fair_value, "distribution_frequency": position.distribution_frequency}
