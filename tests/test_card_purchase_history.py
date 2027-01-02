from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import app.database.model_registry  # noqa: F401
from app.accounting.models.account import Account
from app.accounting.models.bank_account import BankAccount
from app.accounting.models.credit_card_account import CreditCardAccount
from app.accounting.models.journal_entry import JournalEntry
from app.accounting.models.journal_line import JournalLine
from app.accounting.schemas.journal import JournalLineInput
from app.accounting.schemas.card_payment import CardPaymentRequest
from app.accounting.services.card_payment_service import CardPaymentService
from app.accounting.services.card_purchase_history import (
    HistoricalCardOpening, HistoricalCardPurchases, StatementPurchase, historical_zero_opening_date, reconcile_card_purchases,
    set_historical_card_opening,
)
from app.accounting.services.card_statement_service import SAUDI, statement_view
from app.accounting.services.historical_card_payments import HistoricalCardPaymentBatch, reconcile_historical_card_payments
from app.accounting.services.ledger_service import LedgerService
from app.core.models.user import User
from app.database.base import Base
from fastapi import HTTPException


def test_statement_history_preview_rejects_duplicates_and_keeps_balance_unchanged(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        baseline = datetime(2026, 9, 6, 8, tzinfo=SAUDI)
        accounts = {code: Account(code=code, name=name, account_type=kind, normal_balance=normal) for code, name, kind, normal in (
            (2110, "Credit Cards", "LIABILITY", "CREDIT"), (3150, "Opening Balance Equity", "EQUITY", "CREDIT"),
            (1120, "Bank Accounts", "ASSET", "DEBIT"),
            (5900, "Other Expenses", "EXPENSE", "DEBIT"),
        )}
        db.add_all([User(id=1, email="owner@example.com", full_name="Owner"), *accounts.values()])
        card = CreditCardAccount(user_id=1, issuer_bank="ENBD", card_name="Infinite", last4="2750",
                                 currency_code="SAR", credit_limit=1000, current_balance=750, statement_balance=600,
                                 auto_statement_started_at=baseline, auto_statement_opening_balance=550)
        db.add(card)
        db.flush()
        ledger = LedgerService(db)
        ledger.post(user_id=1, description="Opening", transaction_date=baseline, related_reference=f"credit-card:{card.id}",
                    lines=[JournalLineInput(account_id=accounts[3150].id, debit=600),
                           JournalLineInput(account_id=accounts[2110].id, credit=600)])
        ledger.post(user_id=1, description="Old receipt", transaction_date=datetime(2026, 8, 10, 12, tzinfo=SAUDI),
                    related_reference=f"credit-card-expense:{card.id}",
                    lines=[JournalLineInput(account_id=accounts[5900].id, debit=20),
                           JournalLineInput(account_id=accounts[2110].id, credit=20)])
        db.commit()
        rows = [StatementPurchase(purchased_on=date(2026, 8, 10), posted_on=date(2026, 8, 11), merchant="Shop", amount=20),
                StatementPurchase(purchased_on=date(2026, 8, 11), posted_on=date(2026, 8, 12), merchant="Cafe", amount=15)]
        with pytest.raises(ValueError, match="existing opening balance"):
            reconcile_card_purchases(db, 2, card.id, HistoricalCardPurchases(purchases=rows))
        preview = reconcile_card_purchases(db, 1, card.id, HistoricalCardPurchases(purchases=rows))
        assert [row['status'] for row in preview['rows']] == ["review_existing", "ready"]
        assert db.query(JournalEntry).count() == 2
        card.auto_statement_started_at = baseline + timedelta(days=1)
        with pytest.raises(ValueError, match="single opening journal"):
            reconcile_card_purchases(db, 1, card.id, HistoricalCardPurchases(purchases=rows))
        card.auto_statement_opening_balance = Decimal("600")
        assert reconcile_card_purchases(db, 1, card.id, HistoricalCardPurchases(purchases=rows))["opening_date"] == baseline.date()
        card.auto_statement_started_at = baseline
        card.auto_statement_opening_balance = Decimal("550")

        request = HistoricalCardPurchases(purchases=rows, preview=False)
        posted = reconcile_card_purchases(db, 1, card.id, request)
        assert [row['status'] for row in posted['rows']] == ["review_existing", "posted"]
        assert db.query(JournalEntry).count() == 4
        opening = HistoricalCardOpening(opening_date=date(2026, 1, 1), opening_balance=Decimal("545"))
        assert set_historical_card_opening(db, 1, card.id, opening)["status"] == "ready"
        assert db.query(JournalEntry).count() == 4
        confirm = opening.model_copy(update={"preview": False})
        assert set_historical_card_opening(db, 1, card.id, confirm)["status"] == "recorded"
        assert db.query(JournalEntry).count() == 6
        assert set_historical_card_opening(db, 1, card.id, confirm)["status"] == "recorded"
        assert db.query(JournalEntry).count() == 6
        assert card.auto_statement_opening_balance == Decimal("550")
        assert card.current_balance == Decimal('750')
        lines = db.query(JournalLine).filter(JournalLine.account_id == accounts[2110].id).all()
        assert sum(line.credit - line.debit for line in lines) == Decimal('620')
        again = reconcile_card_purchases(db, 1, card.id, request)
        assert [row['status'] for row in again['rows']] == ["review_existing", "already_recorded"]
        assert db.query(JournalEntry).count() == 6

        source = CreditCardAccount(user_id=1, issuer_bank="Other bank", card_name="Signature", last4="1170",
                                   currency_code="SAR", credit_limit=1000, current_balance=500, statement_balance=450,
                                   auto_statement_started_at=baseline, auto_statement_opening_balance=450)
        db.add(source)
        db.flush()
        ledger.post(user_id=1, description="Source opening", transaction_date=baseline,
                    related_reference=f"credit-card:{source.id}",
                    lines=[JournalLineInput(account_id=accounts[3150].id, debit=450),
                           JournalLineInput(account_id=accounts[2110].id, credit=450)])
        zero = HistoricalCardOpening(opening_date=date(2026, 4, 1), opening_balance=Decimal("0"))
        assert set_historical_card_opening(db, 1, source.id, zero)["status"] == "ready"
        assert historical_zero_opening_date(db, source) is None
        assert set_historical_card_opening(db, 1, source.id, zero.model_copy(update={"preview": False}))["status"] == "recorded"
        assert historical_zero_opening_date(db, source) == date(2026, 4, 1)
        assert source.current_balance == Decimal("500")
        assert db.query(JournalEntry).count() == 7
        batch = HistoricalCardPaymentBatch(payments=[
            {"source_last4": "1170", "paid_on": "2026-08-15", "received_on": "2026-08-16", "amount": "30.00"},
            {"source_last4": "1170", "paid_on": "2026-09-07", "received_on": "2026-09-08", "amount": "45.00"},
        ])
        result = reconcile_historical_card_payments(db, 1, card.id, batch)
        assert [row["status"] for row in result["rows"]] == ["ready", "needs_statement"]
        commit = batch.model_copy(update={"preview": False})
        result = reconcile_historical_card_payments(db, 1, card.id, commit)
        assert [row["status"] for row in result["rows"]] == ["posted", "needs_statement"]
        assert db.query(JournalEntry).count() == 10

        bank = BankAccount(user_id=1, bank_name="D360", account_type="CURRENT", account_name="Current",
                           account_identifier="6042", account_identifier_normalized="6042", current_balance=100)
        db.add(bank)
        db.flush()
        bank_batch = HistoricalCardPaymentBatch(payments=[
            {"source_bank_id": bank.id, "source_last4": "6042", "paid_on": "2026-08-19",
             "received_on": "2026-08-20", "amount": "35.00"},
        ])
        assert reconcile_historical_card_payments(db, 1, card.id, bank_batch)["rows"][0]["status"] == "ready"
        commit_bank = bank_batch.model_copy(update={"preview": False})
        bank_result = reconcile_historical_card_payments(db, 1, card.id, commit_bank)
        assert bank_result["rows"][0]["status"] == "posted"
        assert bank_result["bank_balances"][bank.id] == Decimal("65")
        assert card.current_balance == Decimal("750")
        again_bank = reconcile_historical_card_payments(db, 1, card.id, commit_bank)
        assert again_bank["rows"][0]["status"] == "already_recorded"
        assert bank.current_balance == Decimal("65")
        assert db.query(JournalEntry).count() == 12
        assert card.current_balance == Decimal("750")
        assert source.current_balance == Decimal("500")
        result = reconcile_historical_card_payments(db, 1, card.id, commit)
        assert [row["status"] for row in result["rows"]] == ["already_recorded", "needs_statement"]
        assert db.query(JournalEntry).count() == 12

        second_source = CreditCardAccount(user_id=1, issuer_bank="Second bank", card_name="World", last4="9999",
                                          currency_code="SAR", credit_limit=1000, current_balance=200)
        db.add(second_source)
        db.flush()
        service = CardPaymentService(db, 1)
        request = CardPaymentRequest(
            credit_card_id=card.id, payment_credit_card_id=second_source.id,
            credit_card_account_code=2110, payment_account_code=2110, amount=Decimal("30"),
            transaction_date=datetime(2026, 8, 15, tzinfo=SAUDI), record_in_history=True,
            source_included_in_statement_on=date(2026, 9, 1), target_included_in_statement_on=date(2026, 9, 1),
        )
        with pytest.raises(ValueError, match="matching card payment"):
            service.execute(request)
        distinct = request.model_copy(update={"separate_payment_journal_id": result["rows"][0]["journal_entry_id"]})
        service.execute(distinct)
        with pytest.raises(ValueError, match="matching card payment"):
            service.execute(distinct)
        assert card.current_balance == Decimal("750")
        assert second_source.current_balance == Decimal("200")

        monkeypatch.setenv("DATABASE_URL", "sqlite:///:memory:")
        from app.api.v1.accounting import CreditCardCashAdvanceRequest, record_credit_card_cash_advance

        historical_deposit = CreditCardCashAdvanceRequest(
            credit_card_id=card.id, bank_account_id=bank.id, amount=Decimal("75"),
            transaction_date=datetime(2026, 8, 9, 10, tzinfo=SAUDI),
            card_included_in_statement_on=date(2026, 9, 5), description="Statement credit balance returned to bank",
        )
        deposit = record_credit_card_cash_advance(historical_deposit, db, db.get(User, 1))
        assert deposit["bank_balance"] == Decimal("140")
        assert deposit["credit_card_balance"] == Decimal("750")
        with pytest.raises(HTTPException) as duplicate_deposit:
            record_credit_card_cash_advance(historical_deposit, db, db.get(User, 1))
        assert duplicate_deposit.value.status_code == 409
        assert bank.current_balance == Decimal("140")

        later_bank_payment = HistoricalCardPaymentBatch(payments=[{
            "source_bank_id": bank.id, "source_last4": "6042", "paid_on": "2026-10-19", "received_on": "2026-10-20",
            "amount": "30.00", "receiving_statement_on": "2026-11-10",
        }])
        assert reconcile_historical_card_payments(db, 1, card.id, later_bank_payment)["rows"][0]["status"] == "ready"
        later_commit = later_bank_payment.model_copy(update={"preview": False})
        assert reconcile_historical_card_payments(db, 1, card.id, later_commit)["rows"][0]["status"] == "posted"
        assert reconcile_historical_card_payments(db, 1, card.id, later_commit)["rows"][0]["status"] == "already_recorded"
        assert bank.current_balance == Decimal("110")
        assert card.current_balance == Decimal("750")

        card.statement_cutoff_day = 5
        card.payment_due_day = 2
        statement = date(2026, 10, 5)
        covered = HistoricalCardPurchases(covered_statement_on=statement, purchases=[StatementPurchase(
            purchased_on=date(2026, 9, 30), posted_on=date(2026, 10, 2), merchant="Grocery", amount=Decimal("41.25"),
        )])
        as_of = datetime(2026, 10, 6, 12, tzinfo=SAUDI)
        projected = statement_view(db, card, now=as_of)
        count = db.query(JournalEntry).count()
        assert reconcile_card_purchases(db, 1, card.id, covered)["rows"][0]["status"] == "ready"
        assert db.query(JournalEntry).count() == count
        committed = covered.model_copy(update={"preview": False})
        purchase = reconcile_card_purchases(db, 1, card.id, committed)["rows"][0]
        assert purchase["status"] == "posted"
        assert db.query(JournalEntry).count() == count + 2
        offset = db.query(JournalEntry).filter_by(
            related_reference=f"opening-credit-card:{card.id}:statement-history-entry:{purchase['journal_entry_id']}",
        ).one()
        assert offset.transaction_date.date() == date(2026, 9, 30)
        assert str(statement) in offset.description
        assert statement_view(db, card, now=as_of) == projected
        assert card.current_balance == Decimal("750")
        retry = reconcile_card_purchases(db, 1, card.id, committed)["rows"][0]
        assert retry["status"] == "already_recorded" and retry["journal_entry_id"] == purchase["journal_entry_id"]
        assert db.query(JournalEntry).count() == count + 2
        with pytest.raises(ValueError, match="issued statement date"):
            reconcile_card_purchases(db, 1, card.id, covered.model_copy(update={"covered_statement_on": date(2026, 10, 4)}))

        crossing = covered.model_copy(update={"purchases": [StatementPurchase(
            purchased_on=date(2026, 9, 4), posted_on=date(2026, 9, 7), merchant="Market", amount=Decimal("19.30"),
        )]})
        result = reconcile_card_purchases(db, 1, card.id, crossing.model_copy(update={"preview": False}))
        assert result["rows"][0]["status"] == "posted"
        assert statement_view(db, card, now=as_of) == projected
        assert card.current_balance == Decimal("750")
