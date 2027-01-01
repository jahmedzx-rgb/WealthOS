from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.accounting.models import Account, BankAccount, JournalEntry, JournalLine
from app.accounting.models.credit_card_account import CreditCardAccount
from app.accounting.models.month_close import MonthClose
from app.accounting.schemas.card_payment import CardPaymentRequest
from app.accounting.schemas.journal import JournalLineInput
from app.accounting.services.card_payment_service import CardPaymentService
from app.accounting.services.card_statement_service import SAUDI, aware
from app.core.balance_policy import has_insufficient_balance


class StatementPaymentMatch(BaseModel):
    source_last4: str = Field(pattern=r"^\d{4}$")
    source_bank_id: int | None = Field(default=None, gt=0)
    paid_on: date
    received_on: date
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    receiving_statement_on: date | None = None


class HistoricalCardPaymentBatch(BaseModel):
    payments: list[StatementPaymentMatch] = Field(min_length=1, max_length=100)
    preview: bool = True


def _post_bank_payment(service, bank, card, row, checkpoint):
    ledger = service.funds_transfer_service.ledger
    cash = service.account_resolver.get_by_code(1120)
    liability = service.account_resolver.get_by_code(2110)
    equity = service.account_resolver.get_by_code(3150)
    entry = ledger.post(
        user_id=card.user_id, transaction_date=datetime.combine(row.paid_on, time(12), SAUDI),
        related_reference=f"credit-card-payment:{card.id}",
        description=f"SADAD · {bank.bank_name} •• {row.source_last4} to •• {card.last4} · confirmed receipt {row.received_on}",
        lines=[JournalLineInput(account_id=liability.id, debit=row.amount),
               JournalLineInput(account_id=cash.id, credit=row.amount)],
    )
    ledger.post(
        user_id=card.user_id, transaction_date=datetime.combine(checkpoint, time(23, 59, 59), SAUDI),
        related_reference=f"opening-credit-card:{card.id}:statement-history-entry:{entry.id}",
        description=f"Statement reconciliation · •• {card.last4} · JE-{entry.id}",
        lines=[JournalLineInput(account_id=equity.id, debit=row.amount),
               JournalLineInput(account_id=liability.id, credit=row.amount)],
    )
    bank.current_balance -= row.amount
    return entry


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
    bank_ids = {item.source_bank_id for item in batch.payments if item.source_bank_id is not None}
    banks = {bank.id: bank for bank in db.query(BankAccount).filter(
        BankAccount.user_id == user_id, BankAccount.id.in_(bank_ids), BankAccount.currency_code == "SAR",
    ).order_by(BankAccount.id).with_for_update()} if bank_ids else {}
    bank_openings = {}
    for bank_id in banks:
        opening = (db.query(JournalEntry).filter(
            JournalEntry.user_id == user_id,
            or_(JournalEntry.related_reference == f"opening-bank-account:{bank_id}",
                JournalEntry.related_reference.startswith(f"opening-bank-account-adjustment:{bank_id}:")),
        ).order_by(JournalEntry.transaction_date.desc()).first())
        if opening:
            bank_openings[bank_id] = aware(opening.transaction_date).astimezone(SAUDI).date()
    closed = db.query(MonthClose).filter_by(user_id=user_id, status="CLOSED").all()
    amounts = {item.amount for item in batch.payments}
    entries = (db.query(JournalEntry, JournalLine).join(JournalLine, JournalLine.journal_entry_id == JournalEntry.id)
               .join(Account, Account.id == JournalLine.account_id)
               .filter(JournalEntry.user_id == user_id, Account.code.in_((1120, 1130, 2110)),
                       or_(JournalLine.debit.in_(amounts), JournalLine.credit.in_(amounts))).all())
    result = []
    seen = set()
    service = CardPaymentService(db, user_id)
    cash_account = service.account_resolver.get_by_code(1120) if bank_ids else None
    for row in batch.payments:
        if not row.paid_on <= row.received_on <= row.paid_on + timedelta(days=5):
            raise ValueError("The receiving statement date must be within five days of the payment.")
        key = (row.source_bank_id, row.source_last4, row.paid_on, row.amount)
        if key in seen:
            raise ValueError("The same payment appears more than once in the batch.")
        item = {**row.model_dump(), "status": "needs_source"}
        seen.add(key)
        bank = banks.get(row.source_bank_id)
        checkpoint = target_checkpoint
        if row.receiving_statement_on:
            checkpoint = row.receiving_statement_on
            if (row.source_bank_id is None or checkpoint < row.received_on
                    or datetime.combine(checkpoint, time(23, 59, 59), SAUDI) > datetime.now(UTC)):
                raise ValueError("Use an issued receiving card statement that includes this bank payment.")
        if row.source_bank_id is not None:
            if not bank or not bank.account_identifier.endswith(row.source_last4):
                result.append(item)
                continue
            source_checkpoint = target_checkpoint
            reference = f"credit-card-payment:{target.id}"
        else:
            sources = [card for card in cards if card.last4 == row.source_last4 and card.id != target.id]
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
            and (not row.receiving_statement_on or entry.related_reference == reference
                 or ((entry.related_reference or "").startswith("credit-card-sadad:")
                     and entry.related_reference.endswith(f":{target.id}"))
                 or (cash_account and line.account_id == cash_account.id and line.credit == row.amount))
        ]
        exact = next((entry for entry in matches if entry.related_reference == reference and
                      (bank is None or entry.description == f"SADAD · {bank.bank_name} •• {row.source_last4} "
                       f"to •• {target.last4} · confirmed receipt {row.received_on}")), None)
        if exact:
            result.append({**item, "status": "already_recorded", "journal_entry_id": exact.id})
        elif matches:
            result.append({**item, "status": "review_existing", "journal_entry_id": matches[0].id})
        elif ((not row.receiving_statement_on and (row.paid_on >= source_checkpoint or row.received_on >= target_checkpoint))
              or (bank is not None and bank_openings.get(bank.id, date.min) >= row.paid_on)):
            result.append({**item, "status": "needs_statement"})
        elif any(period.period_start <= max(source_checkpoint, checkpoint)
                 and period.period_end >= row.paid_on for period in closed):
            result.append({**item, "status": "closed_period"})
        elif bank is not None and has_insufficient_balance(bank.current_balance, row.amount):
            result.append({**item, "status": "insufficient_bank_balance"})
        elif batch.preview:
            result.append({**item, "status": "ready"})
        elif bank is not None:
            entry = _post_bank_payment(service, bank, target, row, checkpoint)
            result.append({**item, "status": "posted", "journal_entry_id": entry.id})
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
    return {"current_balance": target.current_balance, "rows": result,
            "bank_balances": {bank.id: bank.current_balance for bank in banks.values()}}
