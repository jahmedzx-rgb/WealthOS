from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.accounting.models.account import Account
from app.accounting.models.journal_entry import JournalEntry
from app.accounting.models.journal_line import JournalLine
from app.accounting.services.financial_summary_service import FinancialSummaryService
from app.accounting.services.reporting_service import ReportingService
from app.core.models.currency import Currency
from app.core.models.entity import Entity
from app.core.models.user import User
from app.database.base import Base
from app.investing.models.broker import Broker
from app.investing.models.distribution_announcement import DistributionAnnouncement
from app.investing.models.portfolio import Portfolio
from app.investing.models.portfolio_objective import PortfolioObjective
from app.investing.models.portfolio_strategy import PortfolioStrategy
from app.investing.models.security import Security


def test_us_distribution_and_trade_use_sar_for_accounting_and_preserve_activity_amounts():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()

    user = User(id=1, email="owner@example.com", username="owner", full_name="Owner", base_currency_code="SAR")
    sar = Currency(code="SAR", name="Saudi Riyal", symbol="SAR")
    usd = Currency(code="USD", name="US Dollar", symbol="$")
    db.add_all([user, sar, usd]); db.flush()
    entity = Entity(user_id=user.id, code="PERSONAL", name="Personal", entity_type="PERSONAL", base_currency_id=sar.id)
    strategy = PortfolioStrategy(code="INCOME", name="Income")
    objective = PortfolioObjective(code="CASH_FLOW", name="Cash flow")
    broker = Broker(user_id=user.id, code="US_BROKER", name="US Broker")
    db.add_all([entity, strategy, objective, broker]); db.flush()
    portfolio = Portfolio(code="US", name="US Portfolio", entity_id=entity.id, broker_id=broker.id,
                          strategy_id=strategy.id, objective_id=objective.id, base_currency_id=usd.id,
                          cash_balance=Decimal("19.03"))
    security = Security(symbol="QUSA", name="VistaShares Target 15 USA Quality Income ETF",
                        security_type="ETF", exchange="NYSE_ARCA", currency_code="USD")
    db.add_all([portfolio, security]); db.flush()
    announcement = DistributionAnnouncement(
        user_id=user.id, portfolio_id=portfolio.id, security_id=security.id,
        fingerprint="qusa-usd-test", announcement_date=date.today(), eligibility_date=date.today(),
        payment_date=date.today(), amount_per_unit=Decimal("0.19025"), eligible_quantity=Decimal("100"),
        expected_gross_amount=Decimal("19.03"), withholding_tax_rate=Decimal("0"),
        expected_tax_amount=Decimal("0"), expected_net_amount=Decimal("19.03"),
        currency_code="USD", frequency="MONTHLY", source="official", status="RECEIVED",
    )
    cash = Account(code=1130, name="Brokerage Cash", account_type="ASSET", normal_balance="DEBIT")
    income = Account(code=4200, name="Dividend Income", account_type="REVENUE", normal_balance="CREDIT")
    db.add_all([announcement, cash, income]); db.flush()
    entry = JournalEntry(user_id=user.id, description="QUSA dividend received · US Portfolio",
                         transaction_date=datetime.now(UTC), related_reference=f"QUSA·distribution:{announcement.id}")
    db.add(entry); db.flush()
    db.add_all([
        JournalLine(journal_entry_id=entry.id, account_id=cash.id, debit=Decimal("19.03"), credit=Decimal("0")),
        JournalLine(journal_entry_id=entry.id, account_id=income.id, debit=Decimal("0"), credit=Decimal("19.03")),
    ])
    db.commit()

    summary = FinancialSummaryService(db, user.id).get()

    converted = Decimal("19.03") * Decimal("3.75")
    assert summary["available_cash"] == converted
    assert summary["investment_distributions_total"] == converted
    assert summary["investment_distributions_by_currency"] == {"USD": Decimal("19.03")}
    activity = next(item for item in summary["recent_activity"] if item["id"] == entry.id)
    assert activity["display_amount"] == converted
    assert activity["currency_code"] == "SAR"

    investments = Account(code=1330, name="ETFs", account_type="ASSET", normal_balance="DEBIT")
    trade = JournalEntry(user_id=user.id, description="Buy · QUSA", transaction_date=entry.transaction_date,
                         related_reference=f"portfolio:{portfolio.id}:security:{security.id}")
    db.add_all([investments, trade]); db.flush()
    db.add_all([
        JournalLine(journal_entry_id=trade.id, account_id=investments.id, debit=Decimal("10"), credit=Decimal("0")),
        JournalLine(journal_entry_id=trade.id, account_id=cash.id, debit=Decimal("0"), credit=Decimal("10")),
    ])
    db.commit()

    summary = FinancialSummaryService(db, user.id).get()
    assert summary["available_cash"] == converted - Decimal("37.50")
    assert next(item for item in summary["asset_breakdown"] if item["code"] == 1330)["balance"] == Decimal("37.50")
    trade_activity = next(item for item in summary["recent_activity"] if item["id"] == trade.id)
    assert trade_activity["cash_change"] == Decimal("-37.50")
    assert trade_activity["display_amount"] == Decimal("-10")
    assert trade_activity["currency_code"] == "USD"
    assert ReportingService(db, user.id)._amount(Decimal("10"), trade) == Decimal("37.50")
