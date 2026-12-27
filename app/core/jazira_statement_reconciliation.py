"""Post confirmed movements in the January–November 2026 Aljazira statement."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy.orm import Session

from app.accounting.models import BankAccount, JournalEntry, JournalLine
from app.accounting.models.credit_card_account import CreditCardAccount
from app.accounting.schemas.journal import JournalLineInput
from app.accounting.services.account_resolver import AccountResolver
from app.accounting.services.card_statement_service import statement_view
from app.accounting.services.ledger_service import LedgerService
from app.core.models.entity import Entity
from app.investing.models.portfolio import Portfolio


_ARAMCO_REMITTANCES = (
    ("2026-04-01", "167.62", "March dividend"),
    ("2026-05-05", "7796.57", "April sale proceeds received"),
    ("2026-06-10", "85.51", "June dividend"),
    ("2026-08-30", "94.67", "August dividend"),
)
_SNB_TRANSFERS = (
    ("2026-05-05", "7795.00", "1.00", "0.15"),
    ("2026-10-27", "1149.42", "0.50", "0.08"),
)
_VERIFIED_HISTORICAL_PAYMENTS = (
    (7, "5653", "2026-04-12", "167.62"),
    (7, "5653", "2026-09-03", "94.67"),
    (6, "7191", "2026-04-25", "50.00"),
)


def reconcile_jazira_statement(db: Session) -> list[int]:
    jazira = (db.query(BankAccount)
        .filter(BankAccount.id == 11, BankAccount.account_identifier.endswith("7001"),
                BankAccount.bank_name.ilike("ajb"), BankAccount.currency_code == "SAR")
        .with_for_update()
        .one_or_none())
    if jazira is None:
        return []
    journal = db.query(JournalEntry).filter(JournalEntry.user_id == jazira.user_id)
    required = {"account-transfer:imported:2587", "account-transfer:imported:3236"}
    if journal.filter(JournalEntry.related_reference.in_(required)).count() != len(required):
        return []

    portfolio = (db.query(Portfolio).join(Entity, Entity.id == Portfolio.entity_id)
        .filter(Portfolio.id == 15, Entity.user_id == jazira.user_id,
                Portfolio.name == "Aramco Employee Share Plan", Portfolio.verified_distributions_only.is_(True))
        .with_for_update(of=Portfolio)
        .one_or_none())
    snb = (db.query(BankAccount)
        .filter(BankAccount.user_id == jazira.user_id, BankAccount.id == 3,
                BankAccount.bank_name.ilike("SNB"), BankAccount.account_identifier.endswith("2305"),
                BankAccount.currency_code == "SAR")
        .with_for_update()
        .one_or_none())
    card = (db.query(CreditCardAccount)
        .filter_by(user_id=jazira.user_id, id=6, last4="7191", issuer_bank="AJB",
                   currency_code="SAR", is_active=True)
        .with_for_update()
        .one_or_none())
    resolver = AccountResolver(db)
    cash = resolver.get_by_code(1120)
    brokerage = resolver.get_brokerage_cash_account()
    bank_fees = resolver.get_by_code(5730)
    prefix = "jazira-statement:7001"
    ledger = LedgerService(db)
    ids = []

    def post(day, description, reference, debit, credit, amount):
        entry = ledger.post(
            user_id=jazira.user_id, description=description,
            transaction_date=datetime.fromisoformat(day).replace(tzinfo=UTC),
            related_reference=reference,
            lines=[
                JournalLineInput(account_id=debit.id, debit=amount),
                JournalLineInput(account_id=credit.id, credit=amount),
            ],
        )
        ids.append(entry.id)

    if portfolio is not None:
        for day, value, label in _ARAMCO_REMITTANCES:
            reference = f"account-transfer:{prefix}:aramco:{day}"
            if journal.filter(JournalEntry.related_reference == reference).first():
                continue
            amount = Decimal(value)
            if portfolio.cash_balance < amount:
                continue
            post(day, f"Aramco 9840 to Aljazira 7001 · {label} · bank statement",
                 reference, cash, brokerage, amount)
            portfolio.cash_balance -= amount
            jazira.current_balance += amount

    if snb is not None:
        for day, value, fee, vat in _SNB_TRANSFERS:
            reference = f"account-transfer:{prefix}:snb-2305:{day}"
            if not journal.filter(JournalEntry.related_reference == reference).first():
                amount = Decimal(value)
                post(day, "Aljazira 7001 to SNB current 2305 · bank statement", reference, cash, cash, amount)
                jazira.current_balance -= amount
                snb.current_balance += amount
            for label, charge in (("transfer fee", fee), ("VAT on transfer fee", vat)):
                reference = f"bank-expense:{jazira.id}:{prefix}:{day}:{label}"
                if journal.filter(JournalEntry.related_reference == reference).first():
                    continue
                amount = Decimal(charge)
                post(day, f"Aljazira 7001 · {label} · bank statement", reference, bank_fees, cash, amount)
                jazira.current_balance -= amount

    payment_date = datetime(2026, 10, 13, tzinfo=UTC)
    if card is not None and card.auto_statement_started_at is not None and (
        card.auto_statement_started_at.replace(tzinfo=UTC) < payment_date
    ):
        liability = resolver.get_by_code(2110)
        amount = Decimal("9416.91")
        reference = f"credit-card-payment:{card.id}"
        existing = journal.join(JournalLine, JournalLine.journal_entry_id == JournalEntry.id).filter(
            JournalEntry.related_reference == reference, JournalLine.account_id == liability.id,
            JournalLine.debit == amount, JournalEntry.transaction_date >= payment_date - timedelta(days=1),
            JournalEntry.transaction_date < payment_date + timedelta(days=2),
        ).first()
        if existing is None:
            issued_balance = statement_view(db, card)["statement_balance"]
            post("2026-10-13", "Aljazira 7001 · card payment to 7191 · bank statement",
                 reference, liability, cash, amount)
            card.current_balance -= amount
            card.statement_balance = max(Decimal("0"), issued_balance - amount)
            jazira.current_balance -= amount

    april_receipt_ref = f"bank-income:{jazira.id}:{prefix}:external:2026-04-23"
    if not journal.filter(JournalEntry.related_reference == april_receipt_ref).first():
        # The sender's full account in the statement differs from the owner's,
        # even though both account numbers end in 7001.
        amount = Decimal("50.00")
        post("2026-04-23", "Aljazira 7001 · incoming transfer from external account · booked 24 Apr",
             april_receipt_ref, cash, resolver.get_by_code(4900), amount)
        jazira.current_balance += amount

    for card_id, last4, day, value in _VERIFIED_HISTORICAL_PAYMENTS:
        historical_card = (db.query(CreditCardAccount)
            .filter_by(user_id=jazira.user_id, id=card_id, last4=last4, issuer_bank="AJB", currency_code="SAR")
            .with_for_update()
            .one_or_none())
        if historical_card is None or historical_card.auto_statement_started_at is None:
            continue
        baseline = historical_card.auto_statement_started_at.date()
        payment_date = datetime.fromisoformat(day).replace(tzinfo=UTC)
        if payment_date.date() >= baseline:
            continue
        opening = journal.filter(
            JournalEntry.related_reference.in_(
                [f"credit-card:{card_id}", f"opening-credit-card:{card_id}"],
            ),
        ).first()
        if opening is None:
            continue
        liability = resolver.get_by_code(2110)
        equity = resolver.get_by_code(3150)
        amount = Decimal(value)
        payment_ref = f"credit-card-payment:{card_id}"
        existing = journal.join(JournalLine, JournalLine.journal_entry_id == JournalEntry.id).filter(
            JournalEntry.related_reference == payment_ref,
            JournalLine.account_id == liability.id, JournalLine.debit == amount,
            JournalEntry.transaction_date >= payment_date - timedelta(days=1),
            JournalEntry.transaction_date < payment_date + timedelta(days=2),
        ).first()
        if existing is not None:
            continue
        post(day, f"Aljazira 7001 · card payment to {last4} · bank statement and SMS",
             payment_ref, liability, cash, amount)
        # The verified September baseline already reflects these older payments.
        post(baseline.isoformat(), f"Aljazira card {last4} · opening reconciliation for payment {day}",
             f"opening-credit-card:{card_id}:{prefix}:{day}", equity, liability, amount)
        jazira.current_balance -= amount

    if ids:
        db.commit()
    return ids
