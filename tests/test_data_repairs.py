from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.accounting.models.account import Account
from app.accounting.models.bank_account import BankAccount
from app.accounting.models.journal_entry import JournalEntry, JournalEntryDescriptionAudit
from app.accounting.models.journal_line import JournalLine
from app.core.data_repairs import (
    _SNB_CAPITAL_TRANSFER_DESCRIPTION,
    _WADAIE_INCOME_DESCRIPTION,
    reclassify_snb_capital_funding_as_wadaie_income,
    repair_duplicate_snb_capital_transfer,
)
from app.core.models.currency import Currency
from app.core.models.entity import Entity
from app.core.models.user import User
from app.database.base import Base
from app.document_imports.models import ImportBatch, ImportedOperation
from app.investing.models.broker import Broker
from app.investing.models.portfolio import Portfolio
from app.investing.models.portfolio_objective import PortfolioObjective
from app.investing.models.portfolio_strategy import PortfolioStrategy


def test_known_snb_capital_double_post_is_repaired_once():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine, tables=[
        User.__table__, Currency.__table__, Entity.__table__, Broker.__table__,
        PortfolioStrategy.__table__, PortfolioObjective.__table__, Portfolio.__table__,
        Account.__table__, JournalEntry.__table__, JournalLine.__table__,
        JournalEntryDescriptionAudit.__table__, BankAccount.__table__,
        ImportBatch.__table__, ImportedOperation.__table__,
    ])
    db = sessionmaker(bind=engine)()
    db.add(User(id=1, email="owner@example.com", full_name="Owner"))
    db.add(Currency(id=1, code="SAR", name="Saudi Riyal", symbol="SAR", is_active=True))
    db.add(Entity(id=1, user_id=1, code="PERSONAL-1", name="Owner", entity_type="PERSONAL", base_currency_id=1))
    db.add(Broker(id=1, user_id=1, code="ALAHLI", name="AlAhli Tadawul", is_active=True))
    db.add(PortfolioStrategy(id=1, code="GENERAL", name="General", description="General", is_active=True))
    db.add(PortfolioObjective(id=1, code="GROWTH", name="Growth", description="Growth", is_active=True))
    bank_ledger = Account(code=1120, name="Bank Accounts", account_type="ASSET", normal_balance="DEBIT")
    broker_ledger = Account(code=1130, name="Brokerage Cash", account_type="ASSET", normal_balance="DEBIT")
    rental_income = Account(code=4400, name="Rental Income", account_type="REVENUE", normal_balance="CREDIT")
    interest_income = Account(code=4410, name="Interest Income", account_type="REVENUE", normal_balance="CREDIT")
    db.add_all([
        bank_ledger,
        broker_ledger,
        rental_income,
        interest_income,
        BankAccount(id=1, user_id=1, bank_name="SNB", account_type="CURRENT", account_name="Current account",
                    account_identifier="2305", current_balance=Decimal("39.00"), currency_code="SAR"),
        Portfolio(id=1, code="PORT-AHLI", name="Saudi Stocks", entity_id=1, broker_id=1,
                  strategy_id=1, objective_id=1, base_currency_id=1,
                  cash_balance=Decimal("371.67"), is_active=True),
        ImportBatch(id=1, user_id=1, filename="sms.xml", file_size=1, file_type="application/xml"),
    ])
    db.flush()
    db.add(ImportedOperation(
        id=2580, batch_id=1, operation_type="Transfer",
        description=_SNB_CAPITAL_TRANSFER_DESCRIPTION, amount=Decimal("100"), currency="SAR",
        transaction_date="2026-11-05", confidence=100,
        source_text=_SNB_CAPITAL_TRANSFER_DESCRIPTION, status="CONFIRMED",
        posting_reference="transfer:1",
    ))
    posted_at = datetime(2026, 11, 5, 10, 42, tzinfo=UTC)
    for entry_id in (1, 2):
        db.add(JournalEntry(
            id=entry_id, user_id=1, description=_SNB_CAPITAL_TRANSFER_DESCRIPTION,
            transaction_date=posted_at, related_reference="account-transfer:1120:1130",
        ))
        db.add_all([
            JournalLine(journal_entry_id=entry_id, account_id=bank_ledger.id, debit=0, credit=100),
            JournalLine(journal_entry_id=entry_id, account_id=broker_ledger.id, debit=100, credit=0),
        ])
    db.commit()

    assert repair_duplicate_snb_capital_transfer(db) is True
    assert repair_duplicate_snb_capital_transfer(db) is False

    assert [entry.id for entry in db.query(JournalEntry).all()] == [1]
    assert db.get(JournalEntry, 1).related_reference == "account-transfer:imported:2580"
    assert db.get(BankAccount, 1).current_balance == Decimal("139.00")
    assert db.get(Portfolio, 1).cash_balance == Decimal("271.67")
    assert db.get(ImportedOperation, 2580).posting_reference == "transfer:1"

    # Production retained the older generic transfer reference after the
    # duplicate was removed. The income repair must support that exact state.
    db.get(JournalEntry, 1).related_reference = "account-transfer:1120:1130"
    db.commit()

    assert reclassify_snb_capital_funding_as_wadaie_income(db) is True
    assert reclassify_snb_capital_funding_as_wadaie_income(db) is False

    entry = db.get(JournalEntry, 1)
    operation = db.get(ImportedOperation, 2580)
    assert entry.description == _WADAIE_INCOME_DESCRIPTION
    assert entry.related_reference == "deposit-income:imported:2580"
    assert db.get(BankAccount, 1).current_balance == Decimal("239.00")
    assert db.get(Portfolio, 1).cash_balance == Decimal("271.67")
    assert operation.operation_type == "Income"
    assert operation.posting_reference == "income:1"
    lines = db.query(JournalLine).filter(JournalLine.journal_entry_id == 1).all()
    assert {(line.account.code, line.debit, line.credit) for line in lines} == {
        (1130, Decimal("100.00"), Decimal("0.00")),
        (4410, Decimal("0.00"), Decimal("100.00")),
    }

    # Repair the already-reclassified production state if an earlier pass used
    # legacy code 4400, whose live chart label is Rental Income.
    income_line = next(line for line in lines if Decimal(line.credit) == Decimal("100.00"))
    income_line.account_id = rental_income.id
    db.commit()
    assert reclassify_snb_capital_funding_as_wadaie_income(db) is True
    assert reclassify_snb_capital_funding_as_wadaie_income(db) is False
    assert income_line.account.name == "Interest Income"
    assert db.get(BankAccount, 1).current_balance == Decimal("239.00")
