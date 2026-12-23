from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.accounting.application.transfer_service import TransferService
from app.accounting.models.account import Account
from app.accounting.models.bank_account import BankAccount
from app.accounting.models.journal_entry import JournalEntry
from app.accounting.models.journal_line import JournalLine
from app.accounting.schemas.income import IncomeRequest
from app.accounting.schemas.transfer import TransferRequest
from app.accounting.services.income_service import IncomeService
from app.core.models.user import User
from app.core.models.currency import Currency
from app.core.models.entity import Entity
from app.database.base import Base
from app.investing.models.broker import Broker
from app.investing.models.investment_platform import InvestmentPlatform
from app.investing.models.portfolio import Portfolio
from app.investing.models.portfolio_objective import PortfolioObjective
from app.investing.models.portfolio_strategy import PortfolioStrategy


def test_platform_distribution_then_bank_withdrawal_preserves_remaining_cash():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine, tables=[
        User.__table__, Account.__table__, JournalEntry.__table__, JournalLine.__table__,
        BankAccount.__table__, InvestmentPlatform.__table__,
    ])
    db = sessionmaker(bind=engine)()
    db.add(User(id=1, email="owner@example.com", full_name="Owner"))
    db.add_all([
        Account(code=1120, name="Bank Accounts", account_type="ASSET", normal_balance="DEBIT"),
        Account(code=1130, name="Brokerage and Platform Cash", account_type="ASSET", normal_balance="DEBIT"),
        Account(code=4300, name="Dividend Income", account_type="REVENUE", normal_balance="CREDIT"),
    ])
    db.add(BankAccount(
        id=1, user_id=1, bank_name="D360", account_type="CURRENT", account_name="D360",
        account_identifier="SA0001", current_balance=Decimal("0"), currency_code="SAR",
    ))
    db.add(InvestmentPlatform(
        id=1, user_id=1, code="AFAQ", name="Afaq Capital", name_ar="آفاق المالية",
        country="Saudi Arabia", services=["ALTERNATIVE_INVESTMENTS"],
        cash_balance=Decimal("0"), currency_code="SAR", is_active=True,
    ))
    db.commit()

    IncomeService(db, 1).execute(IncomeRequest(
        income_source="FUND_DISTRIBUTION", accounting_category="DIVIDEND",
        destination_account_code=1130, destination_investment_platform_id=1,
        amount=Decimal("45.34"), transaction_date=datetime(2026, 10, 29, 17, 30, tzinfo=UTC),
        description="Afaq fund distribution",
    ))
    TransferService(db, 1).execute(TransferRequest(
        from_account_code=1130, to_account_code=1120,
        from_investment_platform_id=1, to_bank_account_id=1,
        amount=Decimal("45.00"), transaction_date=datetime(2026, 11, 1, 10, 1, tzinfo=UTC),
        description="Afaq withdrawal to D360",
    ))

    db.expire_all()
    assert db.get(InvestmentPlatform, 1).cash_balance == Decimal("0.34")
    assert db.get(BankAccount, 1).current_balance == Decimal("45.00")


def test_historical_replay_can_overdraw_platform_until_older_income_is_posted(monkeypatch):
    monkeypatch.setenv("HISTORICAL_REPLAY_ALLOW_NEGATIVE_BALANCES", "true")
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine, tables=[
        User.__table__, Account.__table__, JournalEntry.__table__, JournalLine.__table__,
        BankAccount.__table__, InvestmentPlatform.__table__,
    ])
    db = sessionmaker(bind=engine)()
    db.add(User(id=1, email="owner@example.com", full_name="Owner"))
    db.add_all([
        Account(code=1120, name="Bank Accounts", account_type="ASSET", normal_balance="DEBIT"),
        Account(code=1130, name="Brokerage and Platform Cash", account_type="ASSET", normal_balance="DEBIT"),
        BankAccount(id=1, user_id=1, bank_name="D360", account_type="CURRENT", account_name="Main",
                    account_identifier="6042", current_balance=Decimal("0"), currency_code="SAR"),
        InvestmentPlatform(id=1, user_id=1, code="AFAQ", name="Afaq Capital", name_ar="آفاق المالية",
                           country="Saudi Arabia", services=["ALTERNATIVE_INVESTMENTS"],
                           cash_balance=Decimal("0"), currency_code="SAR", is_active=True),
    ])
    db.commit()

    TransferService(db, 1).execute(TransferRequest(
        from_account_code=1130, to_account_code=1120,
        from_investment_platform_id=1, to_bank_account_id=1,
        amount=Decimal("45.00"), transaction_date=datetime(2026, 11, 1, 10, 1, tzinfo=UTC),
        description="Afaq withdrawal to D360",
    ))

    db.expire_all()
    assert db.get(InvestmentPlatform, 1).cash_balance == Decimal("-45.00")
    assert db.get(BankAccount, 1).current_balance == Decimal("45.00")


def test_bank_transfer_can_fund_a_brokerage_portfolio():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine, tables=[
        User.__table__, Currency.__table__, Entity.__table__, Broker.__table__,
        PortfolioStrategy.__table__, PortfolioObjective.__table__, Portfolio.__table__,
        Account.__table__, JournalEntry.__table__, JournalLine.__table__, BankAccount.__table__,
    ])
    db = sessionmaker(bind=engine)()
    db.add(User(id=1, email="owner@example.com", full_name="Owner"))
    db.add(Currency(id=1, code="SAR", name="Saudi Riyal", symbol="SAR", is_active=True))
    db.add(Entity(id=1, user_id=1, code="PERSONAL-1", name="Owner", entity_type="PERSONAL", base_currency_id=1))
    db.add(Broker(id=1, user_id=1, code="SNB_CAPITAL", name="SNB Capital", is_active=True))
    db.add(PortfolioStrategy(id=1, code="GENERAL", name="General", description="General", is_active=True))
    db.add(PortfolioObjective(id=1, code="GROWTH", name="Growth", description="Growth", is_active=True))
    db.add_all([
        Account(code=1120, name="Bank Accounts", account_type="ASSET", normal_balance="DEBIT"),
        Account(code=1130, name="Brokerage Cash", account_type="ASSET", normal_balance="DEBIT"),
        BankAccount(id=1, user_id=1, bank_name="SNB", account_type="CURRENT", account_name="Current account",
                    account_identifier="2305", current_balance=Decimal("200"), currency_code="SAR"),
        Portfolio(id=1, code="PORT-SNB", name="SNB portfolio", entity_id=1, broker_id=1,
                  strategy_id=1, objective_id=1, base_currency_id=1, cash_balance=Decimal("0"), is_active=True),
    ])
    db.commit()

    TransferService(db, 1).execute(TransferRequest(
        from_account_code=1120, to_account_code=1130,
        from_bank_account_id=1, to_portfolio_id=1,
        amount=Decimal("100"), transaction_date=datetime(2026, 11, 5, 10, 42, tzinfo=UTC),
        description="SNB Capital portfolio funding",
    ))

    db.expire_all()
    assert db.get(BankAccount, 1).current_balance == Decimal("100")
    assert db.get(Portfolio, 1).cash_balance == Decimal("100")


def test_imported_bank_to_portfolio_transfer_is_idempotent():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine, tables=[
        User.__table__, Currency.__table__, Entity.__table__, Broker.__table__,
        PortfolioStrategy.__table__, PortfolioObjective.__table__, Portfolio.__table__,
        Account.__table__, JournalEntry.__table__, JournalLine.__table__, BankAccount.__table__,
    ])
    db = sessionmaker(bind=engine)()
    db.add(User(id=1, email="owner@example.com", full_name="Owner"))
    db.add(Currency(id=1, code="SAR", name="Saudi Riyal", symbol="SAR", is_active=True))
    db.add(Entity(id=1, user_id=1, code="PERSONAL-1", name="Owner", entity_type="PERSONAL", base_currency_id=1))
    db.add(Broker(id=1, user_id=1, code="SNB_CAPITAL", name="SNB Capital", is_active=True))
    db.add(PortfolioStrategy(id=1, code="GENERAL", name="General", description="General", is_active=True))
    db.add(PortfolioObjective(id=1, code="GROWTH", name="Growth", description="Growth", is_active=True))
    db.add_all([
        Account(code=1120, name="Bank Accounts", account_type="ASSET", normal_balance="DEBIT"),
        Account(code=1130, name="Brokerage Cash", account_type="ASSET", normal_balance="DEBIT"),
        BankAccount(id=1, user_id=1, bank_name="SNB", account_type="CURRENT", account_name="Current account",
                    account_identifier="2305", current_balance=Decimal("200"), currency_code="SAR"),
        Portfolio(id=1, code="PORT-SNB", name="SNB portfolio", entity_id=1, broker_id=1,
                  strategy_id=1, objective_id=1, base_currency_id=1, cash_balance=Decimal("0"), is_active=True),
    ])
    db.commit()
    request = TransferRequest(
        from_account_code=1120, to_account_code=1130,
        from_bank_account_id=1, to_portfolio_id=1, imported_operation_id=2580,
        amount=Decimal("100"), transaction_date=datetime(2026, 11, 5, 10, 42, tzinfo=UTC),
        description="SNB Capital portfolio funding",
    )

    created = TransferService(db, 1).execute(request)
    replayed = TransferService(db, 1).execute(request)

    assert replayed.id == created.id
    assert db.query(JournalEntry).count() == 1
    assert db.get(BankAccount, 1).current_balance == Decimal("100")
    assert db.get(Portfolio, 1).cash_balance == Decimal("100")

