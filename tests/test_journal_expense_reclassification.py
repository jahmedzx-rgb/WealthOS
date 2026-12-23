from datetime import UTC, datetime
from decimal import Decimal

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.accounting.models.account import Account
from app.accounting.models.journal_entry import JournalEntry
from app.accounting.models.journal_line import JournalLine
from app.api.v1.accounting import JournalEntryExpenseAccountUpdate, update_journal_entry_expense_account
from app.core.models.user import User
from app.database.base import Base


def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine, tables=[User.__table__, Account.__table__, JournalEntry.__table__, JournalLine.__table__])
    return sessionmaker(bind=engine)()


def test_posted_expense_can_be_reclassified_without_changing_amount_or_offset():
    db = session()
    user = User(id=1, email="expense-category@example.com", full_name="Expense Category")
    other = Account(code=5900, name="Other Expenses", account_type="EXPENSE", normal_balance="DEBIT", allow_posting=True, is_active=True)
    living = Account(code=5100, name="Living Expenses", account_type="EXPENSE", normal_balance="DEBIT", allow_posting=True, is_active=True)
    bank = Account(code=1120, name="Bank Accounts", account_type="ASSET", normal_balance="DEBIT", allow_posting=True, is_active=True)
    entry = JournalEntry(user_id=1, description="Lunch kitty", transaction_date=datetime(2026, 11, 3, 14, 53, tzinfo=UTC), related_reference="bank-expense:13")
    db.add_all([user, other, living, bank, entry]); db.flush()
    debit = JournalLine(journal_entry_id=entry.id, account_id=other.id, debit=Decimal("44.00"), credit=Decimal("0"))
    credit = JournalLine(journal_entry_id=entry.id, account_id=bank.id, debit=Decimal("0"), credit=Decimal("44.00"))
    db.add_all([debit, credit]); db.commit()

    result = update_journal_entry_expense_account(entry.id, JournalEntryExpenseAccountUpdate(expense_account_code=5100), db, user)

    db.refresh(debit); db.refresh(credit)
    assert result["expense_account_code"] == 5100
    assert debit.account_id == living.id
    assert debit.debit == Decimal("44.00")
    assert credit.account_id == bank.id
    assert credit.credit == Decimal("44.00")


def test_non_expense_entry_cannot_be_reclassified():
    db = session()
    user = User(id=1, email="transfer@example.com", full_name="Transfer")
    living = Account(code=5100, name="Living Expenses", account_type="EXPENSE", normal_balance="DEBIT", allow_posting=True, is_active=True)
    entry = JournalEntry(user_id=1, description="Internal transfer", transaction_date=datetime(2026, 11, 3, tzinfo=UTC), related_reference="bank-transfer:1:2")
    db.add_all([user, living, entry]); db.commit()

    with pytest.raises(HTTPException) as error:
        update_journal_entry_expense_account(entry.id, JournalEntryExpenseAccountUpdate(expense_account_code=5100), db, user)
    assert error.value.status_code == 422
