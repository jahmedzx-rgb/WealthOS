from datetime import date
from decimal import Decimal

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.accounting.models.account import Account
from app.accounting.models.journal_entry import JournalEntry
from app.accounting.models.journal_line import JournalLine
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
from app.investing.services.distribution_tracking_service import DistributionTrackingService


def test_confirmed_sms_receipt_posts_without_a_current_position_and_is_idempotent():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()

    user = User(id=1, email="owner@example.com", username="owner", full_name="Owner",
                base_currency_code="SAR", default_dividend_withholding_tax_rate=Decimal("30"))
    sar = Currency(code="SAR", name="Saudi Riyal", symbol="SAR")
    usd = Currency(code="USD", name="US Dollar", symbol="$")
    db.add_all([user, sar, usd]); db.flush()
    entity = Entity(user_id=user.id, code="PERSONAL", name="Personal",
                    entity_type="PERSONAL", base_currency_id=sar.id)
    strategy = PortfolioStrategy(code="INCOME", name="Income")
    objective = PortfolioObjective(code="CASH_FLOW", name="Cash flow")
    broker = Broker(user_id=user.id, code="ABYAN", name="Abyan Trade",
                    dividend_withholding_tax_rate=Decimal("30"))
    db.add_all([entity, strategy, objective, broker]); db.flush()
    portfolio = Portfolio(code="ABYAN-US", name="Abyan US Portfolio", entity_id=entity.id,
                          broker_id=broker.id, strategy_id=strategy.id, objective_id=objective.id,
                          base_currency_id=usd.id, cash_balance=Decimal("0"))
    security = Security(symbol="GPIQ", name="Goldman Sachs Nasdaq-100 Premium Income ETF",
                        security_type="ETF", exchange="NASDAQ", currency_code="USD")
    db.add_all([portfolio, security]); db.flush()
    db.add_all([
        Account(code=1130, name="Brokerage Cash", account_type="ASSET", normal_balance="DEBIT"),
        Account(code=4200, name="Dividend Income", account_type="REVENUE", normal_balance="CREDIT"),
        Account(code=5800, name="Taxes", account_type="EXPENSE", normal_balance="DEBIT"),
    ])
    db.commit()

    service = DistributionTrackingService(db, user.id)
    first = service.record_confirmed_receipt(
        portfolio.id, security.id, date(2026, 12, 7), Decimal("10"), Decimal("4.51"),
    )
    second = service.record_confirmed_receipt(
        portfolio.id, security.id, date(2026, 12, 7), Decimal("10"), Decimal("4.51"),
    )

    assert first["gross_amount"] == Decimal("4.51")
    assert first["tax_amount"] == Decimal("1.35")
    assert first["net_amount"] == Decimal("3.16")
    assert second["announcement_id"] == first["announcement_id"]
    assert db.query(DistributionAnnouncement).count() == 1
    assert db.query(JournalEntry).count() == 1
    entry = db.query(JournalEntry).one()
    assert entry.related_reference == f"GPIQ·distribution:{first['announcement_id']}"
    assert sum(Decimal(line.debit) for line in db.query(JournalLine).filter_by(journal_entry_id=entry.id)) == Decimal("4.51")
    assert portfolio.cash_balance == Decimal("3.16")
