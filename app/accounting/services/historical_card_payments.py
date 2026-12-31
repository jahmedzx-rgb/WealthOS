from datetime import date, datetime, time, timedelta
from decimal import Decimal

from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.accounting.models import Account, JournalEntry, JournalLine
from app.accounting.models.credit_card_account import CreditCardAccount
from app.accounting.models.month_close import MonthClose
from app.accounting.schemas.card_payment import CardPaymentRequest
from app.accounting.services.card_payment_service import CardPaymentService
from app.accounting.services.card_statement_service import SAUDI, aware


class StatementPaymentMatch(BaseModel):
    source_last4: str = Field(pattern=r"^\d{4}$")
    paid_on: date
    received_on: date
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)


class HistoricalCardPaymentBatch(BaseModel):
    payments: list[StatementPaymentMatch] = Field(min_length=1, max_length=100)
    preview: bool = True


def reconcile_historical_card_payments(
    db: Session, user_id: int, target_id: int, batch: HistoricalCardPaymentBatch,
) -> dict:
    last_digits = {item.source_last4 for item in batch.payments}
    cards = (db.query(CreditCardAccount).filter(
        CreditCardAccount.user_id == user_id,
        or_(CreditCardAccount.id == target_id, CreditCardAccount.last4.in_(last_digits)),
    ).order_by(CreditCardAccount.id).with_for_update().all())
    target = next((card for card in cards if card.id == target_id), None)
    if not target or not target.is_active or target.currency_code != "SAR" or not target.auto_statement_started_at:
        raise ValueError("An active SAR receiving card with an existing statement balance is required.")
    target_checkpoint = aware(target.auto_statement_started_at).astimezone(SAUDI).date()
    closed = db.query(MonthClose).filter_by(user_id=user_id, status="CLOSED").all()
    amounts = {item.amount for item in batch.payments}
    entries = (db.query(JournalEntry, JournalLine).join(JournalLine, JournalLine.journal_entry_id == JournalEntry.id)
               .join(Account, Account.id == JournalLine.account_id)
               .filter(JournalEntry.user_id == user_id, Account.code.in_((1120, 1130, 2110)),
                       or_(JournalLine.debit.in_(amounts), JournalLine.credit.in_(amounts))).all())
    result = []
    seen = set()
    service = CardPaymentService(db, user_id)
    for row in batch.payments:
        if not row.paid_on <= row.received_on <= row.paid_on + timedelta(days=5):
            raise ValueError("The receiving statement date must be within five days of the payment.")
        if (row.source_last4, row.paid_on, row.amount) in seen:
            raise ValueError("The same payment appears more than once in the batch.")
        seen.add((row.source_last4, row.paid_on, row.amount))
        sources = [card for card in cards if card.last4 == row.source_last4 and card.id != target.id]
        item = {**row.model_dump(), "status": "needs_source"}
        if len(sources) != 1:
            result.append(item)
            continue
        source = sources[0]
        if source.currency_code != target.currency_code or not source.auto_statement_started_at or not source.is_active:
            result.append(item)
            continue
        source_checkpoint = aware(source.auto_statement_started_at).astimezone(SAUDI).date()
        reference = f"credit-card-sadad:{source.id}:{target.id}"
        matches = [
            entry for entry, line in entries
            if (line.credit == row.amount or line.debit == row.amount)
            and row.paid_on - timedelta(days=1) <= aware(entry.transaction_date).astimezone(SAUDI).date()
                <= row.received_on + timedelta(days=1)
        ]
        exact = next((entry for entry in matches if entry.related_reference == reference), None)
        if exact:
            result.append({**item, "status": "already_recorded", "journal_entry_id": exact.id})
        elif matches:
            result.append({**item, "status": "review_existing", "journal_entry_id": matches[0].id})
        elif row.paid_on >= source_checkpoint or row.received_on >= target_checkpoint:
            result.append({**item, "status": "needs_statement"})
        elif any(period.period_start <= max(source_checkpoint, target_checkpoint)
                 and period.period_end >= row.paid_on for period in closed):
            result.append({**item, "status": "closed_period"})
        elif batch.preview:
            result.append({**item, "status": "ready"})
        else:
            entry = service.execute_in_statement_history(CardPaymentRequest(
                credit_card_id=target.id, payment_credit_card_id=source.id,
                credit_card_account_code=2110, payment_account_code=2110,
                amount=row.amount, transaction_date=datetime.combine(row.paid_on, time(12), SAUDI),
                record_in_history=True, source_included_in_statement_on=source_checkpoint,
                target_included_in_statement_on=target_checkpoint,
                description=f"SADAD · •• {source.last4} to •• {target.last4} · confirmed receipt {row.received_on}",
            ), auto_commit=False)
            result.append({**item, "status": "posted", "journal_entry_id": entry.id})
    if not batch.preview:
        db.commit()
    return {"current_balance": target.current_balance, "rows": result}
