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
    backfill_snb_capital_november_sale_sms,
    match_snb_capital_november_statement,
    prefer_phone_synced_snb_capital_sale_sms,
    reclassify_snb_capital_funding_as_wadaie_income,
    reclassify_wadaie_bank_receipts_as_income,
    repair_duplicate_snb_capital_transfer,
)
from app.core.models.currency import Currency
from app.core.models.entity import Entity
from app.core.models.user import User
from app.database.base import Base
from app.document_imports.models import ImportBatch, ImportedOperation
from app.investing.models.broker import Broker
from app.investing.models.investment_platform import InvestmentPlatform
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


def test_wadaie_bank_receipts_are_reclassified_as_income_once():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine, tables=[
        User.__table__, Account.__table__, JournalEntry.__table__, JournalLine.__table__,
        InvestmentPlatform.__table__, ImportBatch.__table__, ImportedOperation.__table__,
    ])
    db = sessionmaker(bind=engine)()
    db.add(User(id=1, email="wadaie-income@example.com", full_name="Wadaie Income"))
    bank_ledger = Account(code=1120, name="Bank Accounts", account_type="ASSET", normal_balance="DEBIT")
    platform_ledger = Account(code=1130, name="Brokerage Cash", account_type="ASSET", normal_balance="DEBIT")
    interest_income = Account(code=4410, name="Interest Income", account_type="REVENUE", normal_balance="CREDIT")
    db.add_all([
        bank_ledger, platform_ledger, interest_income,
        InvestmentPlatform(id=1, user_id=1, code="WADAIE", name="Wadaie", name_ar="ودائع", services=[], cash_balance=Decimal("1000")),
        ImportBatch(id=1, user_id=1, filename="sms.xml", file_size=1, file_type="application/xml"),
    ])
    db.flush()
    for entry_id, amount in ((406, Decimal("252.13")), (407, Decimal("500.00"))):
        description = f"WADAIE · حوالة مالية صادرة من حساب: **3774 القيمة: SAR {amount}"
        db.add(JournalEntry(id=entry_id, user_id=1, description=description, transaction_date=datetime(2026, 11, 1, tzinfo=UTC), related_reference="account-transfer:1130:1120"))
        db.add(ImportedOperation(id=entry_id, batch_id=1, operation_type="Transfer", description=description, amount=amount, currency="SAR", confidence=90, source_text=description, status="CONFIRMED", posting_reference=f"transfer:{entry_id}"))
        db.flush()
        db.add_all([
            JournalLine(journal_entry_id=entry_id, account_id=bank_ledger.id, debit=amount, credit=0),
            JournalLine(journal_entry_id=entry_id, account_id=platform_ledger.id, debit=0, credit=amount),
        ])
    db.commit()

    assert reclassify_wadaie_bank_receipts_as_income(db) is True
    assert reclassify_wadaie_bank_receipts_as_income(db) is False
    assert db.get(InvestmentPlatform, 1).cash_balance == Decimal("1752.13")
    for entry_id in (406, 407):
        entry = db.get(JournalEntry, entry_id)
        operation = db.get(ImportedOperation, entry_id)
        assert entry.related_reference == f"deposit-income:imported:{entry_id}"
        assert operation.operation_type == "Income"
        assert operation.manual_operation_type == "Income"
        assert operation.posting_reference == f"income:{entry_id}"
        credit_line = next(line for line in db.query(JournalLine).filter(JournalLine.journal_entry_id == entry_id).all() if Decimal(line.credit) > 0)
        assert credit_line.account.name == "Interest Income"


def test_snb_capital_november_statement_matches_pending_sms_once():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine, tables=[
        User.__table__, ImportBatch.__table__, ImportedOperation.__table__,
    ])
    db = sessionmaker(bind=engine)()
    db.add(User(id=1, email="statement@example.com", full_name="Statement Owner"))
    db.add(ImportBatch(id=1, user_id=1, filename="sms.xml", file_size=1, file_type="application/xml"))
    db.flush()
    cases = (
        (2581, "Expense", None, "102611050002669", "Trade", Decimal("93.64")),
        (2568, "Expense", None, "122611110001297", "Trade", Decimal("33.12")),
        (2570, "Transfer", Decimal("8.03"), "ALBILAD INVESTMENT", "Income", Decimal("8.03")),
        (2572, "Income", Decimal("205.15"), "STC DIVIDENDS", "Income", Decimal("205.15")),
    )
    for operation_id, old_type, old_amount, token, _new_type, _new_amount in cases:
        body = f"SNB-Capital · matched notification {token}"
        db.add(ImportedOperation(
            id=operation_id, batch_id=1, operation_type=old_type,
            description=body, amount=old_amount, currency="SAR",
            transaction_date="2026-11-01", confidence=58,
            source_text=body, status="PENDING",
        ))
    db.commit()

    assert match_snb_capital_november_statement(db) is True
    assert match_snb_capital_november_statement(db) is False
    for operation_id, _old_type, _old_amount, _token, new_type, new_amount in cases:
        operation = db.get(ImportedOperation, operation_id)
        assert operation.operation_type == new_type
        assert operation.manual_operation_type == new_type
        assert operation.amount == new_amount
        assert operation.currency == "SAR"
        assert operation.classification_key


def test_missing_snb_capital_sale_sms_are_backfilled_once():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine, tables=[
        User.__table__, ImportBatch.__table__, ImportedOperation.__table__,
    ])
    db = sessionmaker(bind=engine)()
    db.add(User(id=1, email="sales@example.com", full_name="Sales Owner"))
    db.add(ImportBatch(id=1, user_id=1, filename="sms.xml", file_size=1, file_type="application/xml"))
    db.add(ImportedOperation(
        id=2569, batch_id=1, operation_type="Trade",
        description="SNB-Capital · 122611110001478", amount=Decimal("5.37"),
        currency="SAR", confidence=58, source_text="SNB-Capital 122611110001478",
        status="PENDING",
    ))
    db.commit()

    assert backfill_snb_capital_november_sale_sms(db) is True
    assert backfill_snb_capital_november_sale_sms(db) is False
    sales = db.query(ImportedOperation).filter(ImportedOperation.description.contains("012611110001106")).order_by(ImportedOperation.amount).all()
    assert [(item.operation_type, item.amount, item.status) for item in sales] == [
        ("Trade", Decimal("25.49"), "PENDING"),
        ("Trade", Decimal("76.44"), "PENDING"),
    ]


def test_phone_synced_snb_sales_replace_temporary_backfill_rows():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine, tables=[
        User.__table__, ImportBatch.__table__, ImportedOperation.__table__,
    ])
    db = sessionmaker(bind=engine)()
    db.add(User(id=1, email="dedupe@example.com", full_name="Dedupe Owner"))
    db.add(ImportBatch(id=1, user_id=1, filename="sms.xml", file_size=1, file_type="application/xml"))
    db.flush()
    for operation_id, confidence, amount in (
        (2863, 96, Decimal("25.49")),
        (2864, 96, Decimal("76.44")),
        (2865, 84, Decimal("25.49")),
        (2866, 84, Decimal("101.93")),
    ):
        db.add(ImportedOperation(
            id=operation_id, batch_id=1, operation_type="Trade",
            description=f"SNB-Capital · 012611110001106 · {operation_id}",
            amount=amount, currency="SAR", confidence=confidence,
            source_text="SNB-Capital 012611110001106", status="PENDING",
        ))
    db.commit()

    assert prefer_phone_synced_snb_capital_sale_sms(db) is True
    assert prefer_phone_synced_snb_capital_sale_sms(db) is False
    assert db.get(ImportedOperation, 2863).status == "IGNORED"
    assert db.get(ImportedOperation, 2864).status == "IGNORED"
    assert db.get(ImportedOperation, 2865).amount == Decimal("25.49")
    assert db.get(ImportedOperation, 2866).amount == Decimal("76.44")
    assert db.get(ImportedOperation, 2865).status == "PENDING"
    assert db.get(ImportedOperation, 2866).status == "PENDING"
