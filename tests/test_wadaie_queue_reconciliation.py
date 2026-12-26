from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import app.database.model_registry  # noqa: F401
from app.accounting.models.account import Account
from app.accounting.models.bank_account import BankAccount
from app.accounting.models.journal_entry import JournalEntry
from app.accounting.models.journal_line import JournalLine
from app.core.models.user import User
from app.core.wadaie_queue_reconciliation import reconcile_statement_verified_wadaie_queue
from app.database.base import Base
from app.document_imports.models import ImportBatch, ImportedOperation
from app.investing.models.investment_platform import InvestmentPlatform


def test_wadaie_queue_links_and_posts_cash_only_once():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(User(id=1, email="owner@example.com", full_name="Owner"))
        bank_ledger = Account(code=1120, name="Bank Accounts", account_type="ASSET", normal_balance="DEBIT")
        platform_ledger = Account(code=1130, name="Brokerage Cash", account_type="ASSET", normal_balance="DEBIT")
        bank = BankAccount(
            user_id=1, bank_name="BSF", account_type="CURRENT", account_name="Current",
            account_identifier="0202", current_balance=Decimal("50"), currency_code="SAR",
        )
        salary = BankAccount(
            user_id=1, bank_name="SNB", account_type="CURRENT", account_name="Salary",
            account_identifier="7304", current_balance=Decimal("500"), currency_code="SAR",
        )
        platform = InvestmentPlatform(
            user_id=1, code="WADAIE", name="Wadaie", name_ar="ودائع", services=[], cash_balance=Decimal("200"),
        )
        original = JournalEntry(
            id=740, user_id=1, description="Statement-confirmed funding",
            transaction_date=datetime(2026, 11, 26, tzinfo=UTC), related_reference="account-transfer:imported:2212",
        )
        db.add_all([bank_ledger, platform_ledger, bank, salary, platform, original])
        db.add(ImportBatch(id=1, user_id=1, filename="sms.xml", file_size=1, file_type="application/xml"))
        db.flush()
        db.add_all([
            JournalLine(journal_entry_id=740, account_id=bank_ledger.id, debit=0, credit=20),
            JournalLine(journal_entry_id=740, account_id=platform_ledger.id, debit=20, credit=0),
        ])
        for operation_id, amount, description, currency in [
            (2501, 20, "عميلنا العزيز، تم إيداع مبلغ 20.00 لحسابك في منصة ودائع.", None),
            (2502, 22, "حوالة مالية صادرة من حساب: 3774** إلى حساب: 0202** القيمة: SAR 22.00 في: 2026-11-28 12:15:15 الرقم المرجعي: 123456", "SAR"),
            (2998, 10, "حوالة مالية صادرة من حساب: 3774** إلى حساب: 9942** القيمة: SAR 10.00 في: 2026-04-07 10:14:53 الرقم المرجعي: 234567", "SAR"),
        ]:
            db.add(ImportedOperation(
                id=operation_id, batch_id=1, operation_type="Transfer", status="PENDING",
                amount=Decimal(amount), currency=currency, transaction_date="2026-11-26T07:45+00:00",
                confidence=100, description=f"WADAIE · {description}", source_text=description,
            ))
        db.commit()

        assert reconcile_statement_verified_wadaie_queue(db) == {"linked": 1, "posted": 1, "held": []}
        assert reconcile_statement_verified_wadaie_queue(db) == {"linked": 0, "posted": 0, "held": []}
        assert db.get(ImportedOperation, 2501).posting_reference == "transfer:740"
        assert db.get(ImportedOperation, 2502).status == "CONFIRMED"
        assert db.get(ImportedOperation, 2998).status == "PENDING"
        assert db.query(JournalEntry).count() == 2
        assert db.get(BankAccount, bank.id).current_balance == Decimal("72")
        assert db.get(BankAccount, salary.id).current_balance == Decimal("500")
        assert db.get(InvestmentPlatform, platform.id).cash_balance == Decimal("178")
        assert {account.code for account in db.query(Account).join(JournalLine)} == {1120, 1130}
