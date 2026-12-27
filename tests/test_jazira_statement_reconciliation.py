from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import app.database.model_registry  # noqa: F401
from app.accounting.models import Account, BankAccount, JournalEntry, JournalLine
from app.accounting.models.credit_card_account import CreditCardAccount
from app.core.jazira_statement_reconciliation import reconcile_jazira_statement
from app.database.base import Base
from app.investing.models.portfolio import Portfolio
from app.core.models.entity import Entity


def test_jazira_reconciliation_posts_only_confirmed_statement_entries_once():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all([
            BankAccount(id=11, user_id=1, bank_name="ajb", account_name="Current",
                        account_type="CURRENT", account_identifier="7001", current_balance=100),
            BankAccount(id=3, user_id=1, bank_name="SNB", account_name="Current",
                        account_type="CURRENT", account_identifier="2305", current_balance=0),
            Entity(id=1, user_id=1, code="PERSONAL", name="Owner", entity_type="PERSONAL", base_currency_id=1),
            Portfolio(id=15, code="PLAN", name="Aramco Employee Share Plan", entity_id=1, strategy_id=1,
                      objective_id=1, base_currency_id=1, verified_distributions_only=True,
                      cash_balance=Decimal("8157.41")),
            CreditCardAccount(id=6, user_id=1, issuer_bank="AJB", card_name="Titanium", last4="7191",
                              credit_limit=25000, current_balance=10000,
                              auto_statement_started_at=datetime(2026, 9, 6, tzinfo=UTC)),
            CreditCardAccount(id=7, user_id=1, issuer_bank="AJB", card_name="Platinum", last4="5653",
                              credit_limit=35000, current_balance=30500, statement_balance=30000,
                              auto_statement_opening_balance=Decimal("30405.33"),
                              auto_statement_started_at=datetime(2026, 9, 6, tzinfo=UTC)),
            Account(code=1120, name="Bank Accounts", account_type="ASSET", normal_balance="DEBIT"),
            Account(code=1130, name="Brokerage Cash", account_type="ASSET", normal_balance="DEBIT"),
            Account(code=2110, name="Credit Cards", account_type="LIABILITY", normal_balance="CREDIT"),
            Account(code=3150, name="Opening Balance Equity", account_type="EQUITY", normal_balance="CREDIT"),
            Account(code=4900, name="Other Income", account_type="REVENUE", normal_balance="CREDIT"),
            Account(code=5730, name="Bank Fees", account_type="EXPENSE", normal_balance="DEBIT"),
            JournalEntry(user_id=1, description="November Aramco transfer", related_reference="account-transfer:imported:2587"),
            JournalEntry(user_id=1, description="October SAB transfer", related_reference="account-transfer:imported:3236"),
            JournalEntry(user_id=1, description="Opening card 5653", related_reference="credit-card:7"),
            JournalEntry(user_id=1, description="Opening card 7191", related_reference="credit-card:6"),
        ])
        db.commit()
        ids = reconcile_jazira_statement(db)
        assert len(ids) == 18
        assert reconcile_jazira_statement(db) == []
        assert db.query(JournalEntry).count() == 22
        assert db.get(Portfolio, 15).cash_balance == Decimal("13.04")
        assert db.get(BankAccount, 3).current_balance == Decimal("8944.42")
        assert db.get(CreditCardAccount, 6).current_balance == Decimal("583.09")
        assert db.get(CreditCardAccount, 7).current_balance == Decimal("30500")
        assert db.get(CreditCardAccount, 7).auto_statement_opening_balance == Decimal("30405.33")
        assert db.query(JournalEntry).filter_by(related_reference="credit-card-payment:7").count() == 2
        assert db.query(JournalEntry).filter_by(related_reference="credit-card-payment:6").count() == 2
        assert db.query(JournalEntry).filter_by(
            related_reference="bank-income:11:jazira-statement:7001:external:2026-04-23",
        ).count() == 1
        for journal_id in ids:
            lines = db.query(JournalLine).filter_by(journal_entry_id=journal_id).all()
            assert sum(line.debit for line in lines) == sum(line.credit for line in lines) > 0
