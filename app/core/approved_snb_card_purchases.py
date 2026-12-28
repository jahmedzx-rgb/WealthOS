"""Post the two approved January purchases matched to the SNB 1943 statement."""

from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal
import re

from app.accounting.models import JournalEntry, JournalLine
from app.accounting.models.credit_card_account import CreditCardAccount
from app.accounting.schemas.expense import ExpenseRequest
from app.accounting.schemas.journal import JournalLineInput
from app.accounting.services.account_resolver import AccountResolver
from app.accounting.services.card_statement_service import aware
from app.accounting.services.expense_service import ExpenseService
from app.accounting.services.ledger_service import LedgerService
from app.core.approved_bank_queue_reconciliation import _bank, run_approved_queue
from app.document_imports.models import ImportBatch, ImportedOperation
from app.mobile_bridge.parser import amount_from_evidence
from app.mobile_bridge.senders import sender_group


_SAUDI = timezone(timedelta(hours=3))
_REVIEWED = {
    3769: ((date(2026, 1, 6), Decimal("77.30"), "kabayan"), None),
    3774: ((date(2026, 1, 7), Decimal("113.00"), "efaa"), None),
}


def _post_purchase(db, operation_id, instructions, _fingerprint):
    anchor = _bank(db, 2, "SNB", "7304")
    if anchor is None:
        return "unverified_owner", None
    card = (db.query(CreditCardAccount)
            .filter_by(user_id=anchor.user_id, last4="1943", currency_code="SAR", is_active=True)
            .with_for_update().one_or_none())
    if card is None or sender_group(card.issuer_bank) != "snb":
        return "unverified_card", None

    draft = (db.query(ImportedOperation).join(ImportBatch)
             .filter(ImportedOperation.id == operation_id, ImportBatch.user_id == anchor.user_id,
                     ImportBatch.status != "REMOVED")
             .with_for_update(of=ImportedOperation).one_or_none())
    if draft is None:
        return "missing_draft", None
    if draft.status != "PENDING" or draft.posting_reference or draft.posted_at:
        return "already_reviewed", draft.matched_entity_id

    purchase_date, amount, merchant = instructions
    if draft.operation_type != "Expense" or draft.currency != "SAR" or not draft.transaction_date:
        return "unverified_draft", None
    timestamp = datetime.fromisoformat(draft.transaction_date)
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=_SAUDI)
    envelope = draft.source_text.split(" | ", 3)
    sender, body = (envelope[1], envelope[3]) if len(envelope) == 4 else ("", "")
    if (timestamp.astimezone(_SAUDI).date() != purchase_date
            or sender_group(sender) != "snb" or merchant not in body.casefold()
            or not re.search(r"(?<![0-9])1943(?![0-9])", body)
            or draft.amount not in (None, Decimal("0"), amount)
            or amount_from_evidence(draft.source_text, draft.description) != amount):
        return "unverified_evidence", None

    start = datetime.combine(purchase_date, time.min, _SAUDI)
    possible_duplicate = (db.query(JournalEntry.id).join(JournalLine)
                          .filter(JournalEntry.user_id == anchor.user_id, JournalLine.debit == amount,
                                  JournalEntry.transaction_date >= start - timedelta(days=1),
                                  JournalEntry.transaction_date < start + timedelta(days=4)).first())
    if possible_duplicate is not None:
        return "possible_duplicate", possible_duplicate.id

    # The statements identify the merchants but do not specify expense categories.
    description = " ".join(draft.description.split())[:255]
    baseline = aware(card.auto_statement_started_at) if card.auto_statement_started_at else None
    balance_before = card.current_balance
    adjustment_id = None
    if baseline and purchase_date < baseline.astimezone(_SAUDI).date():
        accounts = AccountResolver(db)
        liability = accounts.get_by_code(2110)
        opening = (db.query(JournalEntry).join(JournalLine)
                   .filter(JournalEntry.user_id == anchor.user_id,
                           JournalEntry.related_reference.in_((f"opening-credit-card:{card.id}", f"credit-card:{card.id}")),
                           JournalLine.account_id == liability.id,
                           JournalLine.credit == Decimal("99797.44")).one_or_none())
        if (opening is None or card.auto_statement_opening_balance != Decimal("99797.44")
                or baseline.astimezone(_SAUDI).date() != date(2026, 9, 10)
                or aware(opening.transaction_date).astimezone(_SAUDI).date() != date(2026, 9, 10)):
            return "unverified_opening_statement", None
        ledger = LedgerService(db)
        entry = ledger.post(
            user_id=anchor.user_id, description=description, transaction_date=timestamp,
            related_reference=f"credit-card-expense:{card.id}",
            lines=[JournalLineInput(account_id=accounts.get_by_code(5900).id, debit=amount),
                   JournalLineInput(account_id=liability.id, credit=amount)],
        )
        adjustment = ledger.post(
            user_id=anchor.user_id, transaction_date=baseline,
            description=f"SNB 1943 opening reconciliation for purchase {purchase_date} · JE-{entry.id}",
            related_reference=f"opening-credit-card:{card.id}:purchase:{operation_id}",
            lines=[JournalLineInput(account_id=liability.id, debit=amount),
                   JournalLineInput(account_id=accounts.get_by_code(3150).id, credit=amount)],
        )
        adjustment_id = adjustment.id
    else:
        entry = ExpenseService(db, anchor.user_id).execute(ExpenseRequest(
            expense_account_code=5900, payment_credit_card_id=card.id,
            amount=amount, transaction_date=timestamp, description=description,
        ))
    draft.amount = amount
    draft.status = "CONFIRMED"
    draft.posting_reference = entry.related_reference
    draft.matched_entity_type = "journal_entry"
    draft.matched_entity_id = entry.id
    draft.posted_at = datetime.now(UTC)
    db.flush()
    if not db.query(ImportedOperation.id).filter_by(batch_id=draft.batch_id, status="PENDING").first():
        draft.batch.status = "COMPLETED"
    balance_unchanged = card.current_balance == balance_before
    if adjustment_id is not None and not balance_unchanged:
        raise ValueError("Historical purchase unexpectedly changed the card balance.")
    result = {"expense": entry.id, "opening_reconciliation": adjustment_id, "balance_unchanged": balance_unchanged}
    db.commit()
    return "posted", result


def reconcile_approved_snb_card_purchases(engine):
    return run_approved_queue(engine, _REVIEWED, _post_purchase)
