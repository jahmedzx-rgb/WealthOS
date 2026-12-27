from datetime import UTC, datetime
from decimal import Decimal

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.accounting.application.transfer_service import TransferService
from app.accounting.models.account import Account
from app.accounting.models.bank_account import BankAccount
from app.accounting.models.journal_entry import JournalEntry, JournalEntryDescriptionAudit
from app.accounting.models.journal_line import JournalLine
from app.accounting.schemas.transfer import TransferRequest
from app.api.v1.accounting import CardCashPairBankCorrection, TransferBankSourceCorrection, correct_card_cash_pair_bank, correct_transfer_bank_source
from app.core.models.user import User
from app.database.base import Base
from app.document_imports.models import ImportBatch, ImportedOperation
from app.investing.models.investment_platform import InvestmentPlatform


def test_correction_changes_only_bank_balances_and_audit_once():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        user = User(id=1, email="source-correction@example.com", full_name="Account Owner")
        batch = ImportBatch(user_id=1, filename="sample.sms.xml", file_size=10)
        operation = ImportedOperation(batch=batch, operation_type="Transfer", description="Platform funding", amount=Decimal("200.00"), currency="SAR", confidence=90, source_text="Bank transfer")
        previous = BankAccount(user_id=1, bank_name="Test", account_type="CURRENT", account_name="Current", account_identifier="5555", current_balance=Decimal("1000.00"), currency_code="SAR")
        corrected = BankAccount(user_id=1, bank_name="Test", account_type="CURRENT", account_name="Salary", account_identifier="6666", current_balance=Decimal("900.00"), currency_code="SAR")
        platform = InvestmentPlatform(user_id=1, code="TEST", name="Provider", name_ar="المزود", cash_balance=Decimal("10.00"), currency_code="SAR")
        db.add_all([user, batch, operation, previous, corrected, platform, Account(code=1120, name="Bank", account_type="ASSET", normal_balance="DEBIT"), Account(code=1130, name="Brokerage", account_type="ASSET", normal_balance="DEBIT")])
        db.commit()
        posted = TransferService(db, user.id).execute(TransferRequest(
            from_account_code=1120, to_account_code=1130, from_bank_account_id=previous.id,
            to_investment_platform_id=platform.id, imported_operation_id=operation.id,
            amount=Decimal("200.00"), transaction_date=datetime(2026, 1, 4, 9, tzinfo=UTC),
        ))
        operation.status = "CONFIRMED"
        operation.posting_reference = "transfer:2026-01-04T09:00:00.000Z"
        db.commit()
        before = db.query(JournalLine.id, JournalLine.account_id, JournalLine.debit, JournalLine.credit).order_by(JournalLine.id).all()
        request = TransferBankSourceCorrection(previous_bank_account_id=previous.id, corrected_bank_account_id=corrected.id, statement_reference="Verified in bank statement")

        result = correct_transfer_bank_source(posted.id, request, db, user)

        assert result["amount"] == Decimal("200.00")
        assert previous.current_balance == Decimal("1000.00")
        assert corrected.current_balance == Decimal("700.00")
        assert platform.cash_balance == Decimal("210.00")
        assert db.query(JournalEntry).count() == 1
        assert db.query(JournalLine.id, JournalLine.account_id, JournalLine.debit, JournalLine.credit).order_by(JournalLine.id).all() == before
        assert db.query(JournalEntryDescriptionAudit).count() == 1
        assert posted.related_reference == f"account-transfer:imported:{operation.id}"
        assert operation.status == "CONFIRMED"
        with pytest.raises(HTTPException, match="already been corrected"):
            correct_transfer_bank_source(posted.id, request, db, user)
        assert corrected.current_balance == Decimal("700.00")


def test_card_cash_pair_reassigns_both_journals_without_changing_balances():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        user = User(id=1, email="card-pair@example.test", full_name="Account Owner")
        previous = BankAccount(user_id=1, bank_name="Fixture", account_type="CURRENT", account_name="Current", account_identifier="5555", current_balance=1000, currency_code="SAR")
        corrected = BankAccount(user_id=1, bank_name="Fixture", account_type="CURRENT", account_name="Salary", account_identifier="6666", current_balance=900, currency_code="SAR")
        bank = Account(code=1120, name="Bank", account_type="ASSET", normal_balance="DEBIT")
        liability = Account(code=2110, name="Card", account_type="LIABILITY", normal_balance="CREDIT")
        db.add_all([user, previous, corrected, bank, liability])
        db.flush()
        day = datetime(2026, 1, 4, 9, tzinfo=UTC)
        advance = JournalEntry(user_id=user.id, transaction_date=day, description="Cash advance to 5555", related_reference=f"credit-card-cash-advance:7:bank:{previous.id}")
        repay = JournalEntry(user_id=user.id, transaction_date=day, description="Payment from 5555", related_reference="credit-card-payment:7")
        db.add_all([advance, repay])
        db.flush()
        db.add_all([
            JournalLine(journal_entry_id=advance.id, account_id=bank.id, debit=200, credit=0),
            JournalLine(journal_entry_id=advance.id, account_id=liability.id, debit=0, credit=200),
            JournalLine(journal_entry_id=repay.id, account_id=bank.id, debit=0, credit=200),
            JournalLine(journal_entry_id=repay.id, account_id=liability.id, debit=200, credit=0),
        ])
        db.commit()
        request = CardCashPairBankCorrection(previous_bank_account_id=previous.id, corrected_bank_account_id=corrected.id,
            repayment_entry_id=repay.id, statement_reference="Verified in bank statement")
        result = correct_card_cash_pair_bank(advance.id, request, db, user)
        assert result['repayment_entry_id'] == repay.id
        assert advance.related_reference == f"credit-card-cash-advance:7:bank:{corrected.id}"
        assert "6666" in repay.description
        assert (previous.current_balance, corrected.current_balance) == (1000, 900)
        assert db.query(JournalEntry).count() == 2
        assert db.query(JournalEntryDescriptionAudit).count() == 2
        with pytest.raises(HTTPException, match="already changed"):
            correct_card_cash_pair_bank(advance.id, request, db, user)
