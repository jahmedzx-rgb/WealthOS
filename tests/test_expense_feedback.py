from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.accounting.models.account import Account
from app.accounting.models.journal_entry import JournalEntry
from app.accounting.models.journal_line import JournalLine
from app.core.models.user import User
from app.database.base import Base
from app.document_imports.expense_feedback import (
    HOUSE_MAID_ACCOUNT_CODE,
    d360_outgoing_transfer_key,
    learned_house_maid_transfers,
)


def test_house_maid_learning_uses_outgoing_account_pair_across_languages():
    arabic = "حوالة داخلية صادرة من : *1234 مبلغ: SAR 1200 إلى: Beneficiary رقم الحساب: *5678"
    english = "Outgoing Internal transfer: D360 Bank from: *1234 Amount: SAR 1250.00 To: Beneficiary IBAN: *5678"
    assert d360_outgoing_transfer_key("D360 Bank", arabic) == ("1234", "5678")
    assert d360_outgoing_transfer_key("D360 Bank", english) == ("1234", "5678")
    assert d360_outgoing_transfer_key("SAB", english) is None
    assert d360_outgoing_transfer_key("D360 Bank", english.replace("Outgoing", "Incoming")) is None
    assert d360_outgoing_transfer_key("D360 Bank", english.replace("5678", "1234")) is None
    assert d360_outgoing_transfer_key("D360 Bank", english.replace("5678", "5679")) != ("1234", "5678")


def test_recategorized_journal_teaches_the_rule_only_for_its_owner():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(
        engine, tables=[User.__table__, Account.__table__, JournalEntry.__table__, JournalLine.__table__],
    )
    with Session(engine) as db:
        db.add_all([
            User(id=1, email="first@example.com", full_name="First"),
            User(id=2, email="second@example.com", full_name="Second"),
        ])
        maid = Account(code=HOUSE_MAID_ACCOUNT_CODE, name="House Maid Expense", account_type="EXPENSE", normal_balance="DEBIT")
        other = Account(code=5900, name="Other Expenses", account_type="EXPENSE", normal_balance="DEBIT")
        entry = JournalEntry(
            user_id=1,
            related_reference="bank-expense:4",
            description="D360 Bank · Outgoing Internal transfer from *1234 Amount: SAR 1200 To: Beneficiary IBAN: *5678",
        )
        db.add_all([maid, other, entry])
        db.flush()
        expense_line = JournalLine(journal_entry_id=entry.id, account_id=other.id, debit=1200, credit=0)
        db.add(expense_line)
        db.commit()
        assert learned_house_maid_transfers(db, 1) == set()

        expense_line.account_id = maid.id
        db.commit()
        assert learned_house_maid_transfers(db, 1) == {("1234", "5678")}
        assert learned_house_maid_transfers(db, 2) == set()

        expense_line.account_id = other.id
        db.commit()
        assert learned_house_maid_transfers(db, 1) == set()
