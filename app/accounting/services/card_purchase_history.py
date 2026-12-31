from datetime import date, datetime, time, timedelta
from decimal import Decimal
from hashlib import sha256

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.accounting.models.account import Account
from app.accounting.models.credit_card_account import CreditCardAccount
from app.accounting.models.journal_entry import JournalEntry
from app.accounting.models.journal_line import JournalLine
from app.accounting.models.month_close import MonthClose
from app.accounting.schemas.journal import JournalLineInput
from app.accounting.services.account_resolver import AccountResolver
from app.accounting.services.card_statement_service import SAUDI, aware
from app.accounting.services.ledger_service import LedgerService


class StatementPurchase(BaseModel):
    purchased_on: date
    posted_on: date
    merchant: str = Field(min_length=2, max_length=120, pattern=r"\S")
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    occurrence: int = Field(default=1, ge=1, le=100)


class HistoricalCardPurchases(BaseModel):
    purchases: list[StatementPurchase] = Field(min_length=1, max_length=250)
    preview: bool = True


def reconcile_card_purchases(db: Session, user_id: int, card_id: int, request: HistoricalCardPurchases) -> dict:
    card = db.query(CreditCardAccount).filter_by(user_id=user_id, id=card_id, is_active=True).with_for_update().one_or_none()
    if card is None or not card.auto_statement_started_at or card.currency_code != "SAR":
        raise ValueError("A SAR card with an existing opening balance is required.")
    baseline = aware(card.auto_statement_started_at)
    baseline_day = baseline.astimezone(SAUDI).date()
    accounts = AccountResolver(db)
    liability = accounts.get_by_code(2110)
    opening = (db.query(JournalEntry, JournalLine)
               .join(JournalLine, JournalLine.journal_entry_id == JournalEntry.id)
               .filter(JournalEntry.user_id == user_id,
                       JournalEntry.related_reference.in_((f"opening-credit-card:{card.id}", f"credit-card:{card.id}")),
                       JournalLine.account_id == liability.id, JournalLine.credit > 0).all())
    if len(opening) != 1 or aware(opening[0][0].transaction_date).astimezone(SAUDI).date() != baseline_day:
        raise ValueError("A single opening journal must match the card's opening date.")
    # The issued statement balance can be updated independently of opening debt.
    opening_entry, opening_debt = opening[0]
    equity_line = (db.query(JournalLine).join(Account, Account.id == JournalLine.account_id)
                   .filter(JournalLine.journal_entry_id == opening_entry.id, Account.code.in_((3150, 3200)),
                           JournalLine.debit == opening_debt.credit, JournalLine.credit == 0).one_or_none())
    if equity_line is None:
        raise ValueError("The opening journal must contain the corresponding opening equity debit.")

    purchase_ref = f"credit-card-expense:{card.id}"
    marker = f"opening-credit-card:{card.id}:historical-purchase:"
    old_rows = (db.query(JournalEntry, JournalLine).join(JournalLine, JournalLine.journal_entry_id == JournalEntry.id)
                .join(Account, Account.id == JournalLine.account_id)
                .filter(JournalEntry.user_id == user_id, JournalEntry.related_reference == purchase_ref,
                        Account.code == 2110, JournalLine.credit > 0).all())
    old_adjustments = {row[0] for row in db.query(JournalEntry.related_reference)
                       .filter(JournalEntry.user_id == user_id, JournalEntry.related_reference.startswith(marker)).all()}
    closed = db.query(MonthClose).filter_by(user_id=user_id, status="CLOSED").all()
    history_expense = accounts.get_by_code(5900)
    ledger = LedgerService(db)
    result = []
    seen = set()

    for item in request.purchases:
        if not item.purchased_on <= item.posted_on < baseline_day:
            raise ValueError("Every purchase and its bank posting must predate the opening balance.")
        merchant = " ".join(item.merchant.split())
        fingerprint = f"{item.purchased_on}|{item.posted_on}|{item.amount:.2f}|{merchant.casefold()}|{item.occurrence}"
        reference = marker + sha256(fingerprint.encode()).hexdigest()[:24]
        if reference in seen:
            raise ValueError("The same statement row appears more than once in this batch.")
        seen.add(reference)
        row = {"date": item.purchased_on, "merchant": merchant, "amount": item.amount}
        if reference in old_adjustments:
            result.append({**row, "status": "already_recorded"})
            continue
        if any(period.period_start <= day <= period.period_end for period in closed for day in (item.purchased_on, baseline_day)):
            result.append({**row, "status": "closed_period"})
            continue
        if any(line.credit == item.amount and item.purchased_on - timedelta(days=1) <=
               aware(entry.transaction_date).astimezone(SAUDI).date() <= item.posted_on + timedelta(days=1)
               for entry, line in old_rows):
            result.append({**row, "status": "review_existing"})
            continue
        if request.preview:
            result.append({**row, "status": "ready"})
            continue
        entry = ledger.post(
            user_id=user_id, transaction_date=datetime.combine(item.purchased_on, time(12), SAUDI),
            related_reference=purchase_ref,
            description=f"{merchant} · Statement card •• {card.last4} · bank posting {item.posted_on}",
            lines=[JournalLineInput(account_id=history_expense.id, debit=item.amount),
                   JournalLineInput(account_id=liability.id, credit=item.amount)],
        )
        ledger.post(
            user_id=user_id, transaction_date=baseline, related_reference=reference,
            description=f"Card •• {card.last4} · opening balance offset · JE-{entry.id}",
            lines=[JournalLineInput(account_id=liability.id, debit=item.amount),
                   JournalLineInput(account_id=equity_line.account_id, credit=item.amount)],
        )
        result.append({**row, "status": "posted", "journal_entry_id": entry.id})
    if not request.preview:
        db.commit()
    return {"opening_date": baseline_day, "card_balance": card.current_balance, "rows": result}
