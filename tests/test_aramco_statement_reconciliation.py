from datetime import date
from decimal import Decimal

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import app.database.model_registry
from app.accounting.models.account import Account
from app.accounting.models.journal_entry import JournalEntry
from app.accounting.models.journal_line import JournalLine
from app.core.aramco_statement_reconciliation import (
    reconcile_aramco_employee_statements,
    reconcile_aramco_january_opening,
)
from app.core.models.currency import Currency
from app.core.models.entity import Entity
from app.core.models.user import User
from app.database.base import Base
from app.investing.models.broker import Broker
from app.investing.models.distribution_announcement import DistributionAnnouncement
from app.investing.models.portfolio import Portfolio
from app.investing.models.portfolio_objective import PortfolioObjective
from app.investing.models.portfolio_strategy import PortfolioStrategy
from app.investing.models.position import Position
from app.investing.models.security import Security
from app.investing.models.trade import Trade
from app.investing.services.distribution_tracking_service import (
    CONFIRMED_RECEIPT_SOURCE,
    DistributionTrackingService,
)


def test_statement_reconciliation_preserves_november_and_blocks_unverified_dividends(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all([
            User(id=1, email="owner@example.com", full_name="Owner"),
            Currency(id=1, code="SAR", name="Saudi Riyal", symbol="SAR"),
            Entity(id=1, user_id=1, code="PERSONAL", name="Owner", entity_type="PERSONAL", base_currency_id=1),
            Broker(id=1, user_id=1, code="SNBC", name="AlAhli Capital"),
            PortfolioStrategy(id=1, code="INCOME", name="Income"),
            PortfolioObjective(id=1, code="GROWTH", name="Growth"),
            Security(id=1, symbol="2222", name="Saudi Aramco", exchange="TADAWUL",
                     security_type="STOCK", currency_code="SAR"),
            Account(code=1130, name="Brokerage Cash", account_type="ASSET", normal_balance="DEBIT"),
            Account(code=1320, name="Saudi Stocks", account_type="ASSET", normal_balance="DEBIT"),
            Account(code=3150, name="Opening Balance Equity", account_type="EQUITY", normal_balance="CREDIT"),
            Account(code=4300, name="Dividend Income", account_type="REVENUE", normal_balance="CREDIT"),
            Account(code=4600, name="Realized Gains", account_type="REVENUE", normal_balance="CREDIT"),
            Account(code=5610, name="Trading Fees", account_type="EXPENSE", normal_balance="DEBIT"),
            Account(code=5800, name="Taxes", account_type="EXPENSE", normal_balance="DEBIT"),
        ])
        portfolio = Portfolio(
            id=15, code="PLAN", name="Aramco Employee Share Plan", portfolio_number="test-9840",
            entity_id=1, broker_id=1, strategy_id=1, objective_id=1, base_currency_id=1, cash_balance=0,
        )
        db.add(portfolio)
        day = date(2026, 11, 25)
        db.add(DistributionAnnouncement(
            id=47, user_id=1, portfolio_id=15, security_id=1, fingerprint="confirmed:15:1:2026-11-25",
            payment_date=day, eligibility_date=day, eligible_quantity=320, amount_per_unit=Decimal("0.3393125"),
            expected_gross_amount=Decimal("108.58"), expected_net_amount=Decimal("108.58"),
            currency_code="SAR", status="RECEIVED", source=CONFIRMED_RECEIPT_SOURCE,
        ))
        db.add_all([
            JournalEntry(id=1088, user_id=1, description="November receipt", related_reference="2222·distribution:47"),
            JournalEntry(id=1089, user_id=1, description="November transfer", related_reference="account-transfer:imported:2587"),
        ])
        db.commit()

        result = reconcile_aramco_employee_statements(db)
        assert result is not None and len(result["journal_ids"]) == 15
        assert reconcile_aramco_employee_statements(db) is None
        assert db.query(JournalEntry).count() == 17
        assert db.get(JournalEntry, 1088).description == "November receipt"
        assert db.get(JournalEntry, 1089).description == "November transfer"
        holding = db.query(Position).one()
        assert holding.quantity == 320
        assert (holding.quantity * holding.average_cost).quantize(Decimal("0.01")) == Decimal("8767.95")
        assert db.query(Trade).one().commission == Decimal("13.59")
        assert portfolio.cash_balance == Decimal("8157.41")
        for entry_id in result["journal_ids"]:
            lines = db.query(JournalLine).filter_by(journal_entry_id=entry_id).all()
            assert sum(line.debit for line in lines) == sum(line.credit for line in lines) > 0
        dividends = db.query(DistributionAnnouncement).order_by(DistributionAnnouncement.payment_date).all()
        assert [item.expected_net_amount for item in dividends] == list(map(Decimal, (
            "167.62", "85.51", "94.67", "108.58",
        )))
        assert portfolio.verified_distributions_only

        class TestDate(date):
            @classmethod
            def today(cls):
                return cls(2026, 12, 27)

        monkeypatch.setattr("app.investing.services.distribution_tracking_service.date", TestDate)
        db.add(DistributionAnnouncement(
            user_id=1, portfolio_id=15, security_id=1, fingerprint="unverified-test",
            payment_date=day, eligibility_date=day, eligible_quantity=320, amount_per_unit=Decimal("1"),
            expected_gross_amount=Decimal("320"), expected_net_amount=Decimal("320"),
            currency_code="SAR", status="AWAITING_RECEIPT", source="Market estimate",
        ))
        # November was balanced before the bank transfer. Give the fixture its cash
        # and income lines so settlement recognizes the existing receipt as complete.
        for code, debit, credit in ((1130, "108.58", "0"), (4300, "0", "108.58")):
            account = db.query(Account).filter_by(code=code).one()
            db.add(JournalLine(journal_entry_id=1088, account_id=account.id, debit=Decimal(debit), credit=Decimal(credit)))
        db.commit()
        assert DistributionTrackingService(db, 1).sync()["positions_checked"] == 0
        assert db.query(JournalEntry).count() == 17
        assert portfolio.cash_balance == Decimal("8157.41")

        opening = db.query(JournalEntry).filter(
            JournalEntry.related_reference == "opening-portfolio:15:aramco-2026-statement:shares:2026-01-31",
        ).one()
        transfer_id = reconcile_aramco_january_opening(db)
        assert transfer_id is not None
        assert reconcile_aramco_january_opening(db) is None
        assert db.query(JournalEntry).count() == 18
        assert opening.transaction_date.date() == date(2026, 1, 1)
        assert db.get(JournalEntry, transfer_id).transaction_date.date() == date(2026, 1, 5)
        january_costs = [
            sum(line.debit for line in db.query(JournalLine).filter_by(journal_entry_id=entry_id))
            for entry_id in (opening.id, transfer_id)
        ]
        assert january_costs == [Decimal("12335.91"), Decimal("415.35")]
        assert holding.quantity == 320
        assert portfolio.cash_balance == Decimal("8157.41")
