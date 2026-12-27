from decimal import Decimal

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import app.database.model_registry  # noqa: F401
from app.accounting.models import Account, BankAccount, JournalEntry
from app.core.d360_statement_reconciliation import reconcile_d360_statement_drafts
from app.database.base import Base
from app.document_imports.models import ImportBatch, ImportedOperation


def test_post_verified_d360_statement_drafts_once():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all([
            BankAccount(id=3, user_id=1, bank_name="SNB", account_name="Current",
                        account_type="CURRENT", account_identifier="2305", current_balance=0),
            BankAccount(id=4, user_id=1, bank_name="D360", account_name="Current",
                        account_type="CURRENT", account_identifier="6042", current_balance=5000),
            Account(code=1120, name="Bank Accounts", account_type="ASSET", normal_balance="DEBIT"),
            Account(code=5940, name="House Maid Expense", account_type="EXPENSE", normal_balance="DEBIT"),
            Account(code=5340, name="Vehicle Maintenance", account_type="EXPENSE", normal_balance="DEBIT"),
            Account(code=4900, name="Other Income", account_type="REVENUE", normal_balance="CREDIT"),
            ImportBatch(id=1, user_id=1, filename="phone.sms.xml", file_size=30, file_type="application/xml"),
        ])
        for operation_id, amount, day, details in (
            (3363, "14.14", "2026-01-20", "outgoing to 2305"),
            (3350, "1100.00", "2026-10-29", "outgoing to 9829"),
            (3456, "3360.00", "2026-02-19", "incoming from FAISAL ALJU"),
            (3367, "52.75", "2026-01-21", "outgoing to a different destination"),
        ):
            db.add(ImportedOperation(
                id=operation_id, batch_id=1, operation_type="Transfer",
                description=f"D360 Bank · {details}", amount=Decimal(amount), currency="SAR",
                transaction_date=f"{day}T11:00:00+03:00", confidence=100,
                source_text=details, status="PENDING",
            ))
        db.commit()
        assert len(reconcile_d360_statement_drafts(db)) == 3
        assert reconcile_d360_statement_drafts(db) == []
        assert db.query(JournalEntry).count() == 3
        assert db.get(BankAccount, 3).current_balance == Decimal("14.14")
        assert db.get(BankAccount, 4).current_balance == Decimal("7245.86")
        assert db.get(ImportedOperation, 3363).status == "CONFIRMED"
        assert db.get(ImportedOperation, 3350).operation_type == "Expense"
        assert db.get(ImportedOperation, 3456).operation_type == "Income"
        assert db.get(ImportedOperation, 3367).status == "PENDING"
