"""One-time opening and confirmed statement reconciliation for SNB card 1943."""

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
import re

from sqlalchemy import or_

from app.accounting.models import JournalEntry, JournalLine
from app.accounting.models.credit_card_account import CreditCardAccount
from app.accounting.schemas.journal import JournalLineInput
from app.accounting.services.account_resolver import AccountResolver
from app.accounting.services.card_statement_service import SAUDI, aware
from app.accounting.services.ledger_service import LedgerService
from app.core.approved_bank_queue_reconciliation import _bank, run_approved_queue
from app.core.approved_non_card_transfers import _close_draft
from app.document_imports.models import ImportBatch, ImportedOperation
from app.mobile_bridge.parser import is_sensitive_authentication_message, normalize, parse_financial_message
from app.mobile_bridge.senders import sender_group


# Statement transaction date, exact bank movement date, owned bank, signed card movement.
PLAN = {
    0: (('2025-12-10', '2025-12-10', 0, '', '14076.58'), None),
    1: (('2026-08-16', '2026-08-16', 2, '7304', '-12500.00'), None),
    2: (('2026-08-17', '2026-08-16', 2, '7304', '17500.00'), None),
    3: (('2026-08-17', '2026-08-16', 2, '7304', '12500.00'), None),
    4: (('2026-08-25', '2026-08-24', 2, '7304', '500.00'), None),
    5: (('2026-09-03', '2026-09-03', 2, '7304', '-859.12'), None),
    6: (('2026-09-06', '2026-09-05', 2, '7304', '797.44'), None),
    7: (('2026-09-21', '2026-09-21', 2, '7304', '-25000.00'), None),
    8: (('2026-09-21', '2026-09-21', 2, '7304', '-21600.00'), None),
    9: (('2026-09-21', '2026-09-21', 2, '7304', '-8406.16'), None),
    10: (('2026-09-22', '2026-09-21', 2, '7304', '8431.28'), None),
    11: (('2026-09-22', '2026-09-21', 2, '7304', '21568.72'), None),
    12: (('2026-10-02', '2026-10-02', 2, '7304', '-2433.31'), None),
    13: (('2026-10-19', '2026-10-19', 2, '7304', '-40016.26'), None),
    14: (('2026-10-19', '2026-10-19', 3, '2305', '-79.58'), None),
    15: (('2026-10-19', '2026-10-19', 3, '2305', '-20000.00'), None),
    16: (('2026-10-19', '2026-10-19', 3, '2305', '-9470.85'), None),
}
CHECKPOINT = date(2026, 9, 10)


def _line(account, amount):
    return JournalLineInput(account_id=account.id, debit=max(amount, Decimal("0")), credit=max(-amount, Decimal("0")))


def _queue(db, entry, bank_suffix, bank_day, amount, payment):
    rows = (db.query(ImportedOperation).join(ImportBatch)
            .filter(ImportBatch.user_id == entry.user_id, ImportBatch.status != "REMOVED",
                    ImportedOperation.status == "PENDING", ImportedOperation.posting_reference.is_(None),
                    ImportedOperation.posted_at.is_(None), ImportedOperation.currency == "SAR",
                    ImportedOperation.amount == amount,
                    ImportedOperation.transaction_date.startswith(bank_day.isoformat()),
                    ImportedOperation.source_text.contains("1943"),
                    ImportedOperation.source_text.contains(bank_suffix))
            .with_for_update(of=ImportedOperation).all())
    matched = []
    for draft in rows:
        parts = (draft.source_text or "").split(" | ", 3)
        if len(parts) != 4 or sender_group(parts[1]) != "snb" or is_sensitive_authentication_message(parts[3]):
            continue
        body = normalize(parts[3])
        if not all(re.search(rf"(?<!\d){last4}(?!\d)", body) for last4 in ("1943", bank_suffix)):
            continue
        operation = parse_financial_message(parts[1], parts[3], aware(datetime.fromisoformat(draft.transaction_date)))
        if not operation or operation.amount != amount:
            continue
        if payment and operation.operation_type != "Card payment":
            continue
        if not payment and not re.match(r"\s*(?:سحب من بطاقة|[إا]يداع من بطاقة|cash (?:transfer|advance))", body, re.I):
            continue
        matched.append(draft)
    if len(matched) == 1:
        draft, = matched
        _close_draft(db, draft, entry)
        draft.operation_type = "Card payment" if payment else "Transfer"
        db.flush()
        return 1
    return 0


def _checkpoint_entry(journal, liability, card_id):
    candidates = (journal.join(JournalLine).filter(
        JournalEntry.related_reference.in_((f"opening-credit-card:{card_id}", f"credit-card:{card_id}")),
        JournalLine.account_id == liability.id, JournalLine.credit == Decimal("99797.44")
    ).all())
    candidates = [entry for entry in candidates if aware(entry.transaction_date).astimezone(SAUDI).date() == CHECKPOINT]
    return candidates[0] if len(candidates) == 1 else None


def _opening(db, journal, card, checkpoint, liability, equity, day, amount):
    ref = f"opening-credit-card:{card.id}:statement-start-20251210"
    bridge = f"opening-credit-card:{card.id}:statement-bridge-20260910"
    recorded = journal.filter(JournalEntry.related_reference.in_([ref, bridge])).all()
    if recorded:
        return ("already_posted" if len(recorded) == 2 else "partial_opening"), [entry.id for entry in recorded]
    ledger = LedgerService(db)
    entry = ledger.post(user_id=card.user_id, transaction_date=datetime.combine(day, time(23, 59, 59), SAUDI),
                        related_reference=ref, description="SNB 1943 · opening balance from 10 Dec 2025 statement",
                        lines=[_line(equity, amount), _line(liability, -amount)])
    offset = ledger.post(user_id=card.user_id, transaction_date=aware(checkpoint.transaction_date),
                         related_reference=bridge, description=f"SNB 1943 · opening balance carried into September · JE-{entry.id}",
                         lines=[_line(liability, amount), _line(equity, -amount)])
    db.commit()
    return "opening_recorded", [entry.id, offset.id]


def _process(db, index, evidence, _unused):
    card_date, bank_date, bank_id, suffix, value = evidence
    card_day, bank_day = date.fromisoformat(card_date), date.fromisoformat(bank_date)
    signed = Decimal(value)
    anchor = _bank(db, 2, "SNB", "7304")
    if anchor is None:
        return "owner_unverified", None
    card = (db.query(CreditCardAccount).filter_by(user_id=anchor.user_id, last4="1943", currency_code="SAR", is_active=True)
            .with_for_update().one_or_none())
    if card is None or sender_group(card.issuer_bank) != "snb":
        return "card_unverified", None
    resolver = AccountResolver(db)
    liability = resolver.get_by_code(2110)
    cash = resolver.get_by_code(1120)
    equity = resolver.get_by_code(3150)
    journal = db.query(JournalEntry).filter(JournalEntry.user_id == card.user_id)
    checkpoint = _checkpoint_entry(journal, liability, card.id)
    if checkpoint is None or not card.auto_statement_started_at:
        return "september_checkpoint_unverified", None
    if index == 0:
        return _opening(db, journal, card, checkpoint, liability, equity, card_day, signed)

    bank = _bank(db, bank_id, "SNB", suffix, anchor.user_id)
    if bank is None:
        return "bank_unverified", None
    amount, payment = abs(signed), signed < 0
    ref = f"credit-card-payment:{card.id}" if payment else f"credit-card-cash-advance:{card.id}:bank:{bank.id}"
    first = datetime.combine(bank_day - timedelta(days=1), time.min, SAUDI)
    last = datetime.combine(card_day + timedelta(days=2), time.min, SAUDI)
    side_card = JournalLine.debit if payment else JournalLine.credit
    side_bank = JournalLine.credit if payment else JournalLine.debit
    candidates = (journal.join(JournalLine)
                  .filter(JournalLine.account_id == liability.id, side_card == amount,
                          JournalEntry.transaction_date >= first, JournalEntry.transaction_date < last).all())
    direct = [entry for entry in candidates if (entry.related_reference or "") == ref]
    if len(direct) == 1:
        entry = direct[0]
        description = entry.description or ""
        if payment and not re.search(rf"(?<!\d){suffix}(?!\d)", description):
            return "existing_card_payment_check_bank", entry.id
        return "existing_match", [entry.id, _queue(db, entry, suffix, bank_day, amount, payment)]
    for entry in candidates:
        other_ref = entry.related_reference or ""
        parts = other_ref.split(":")
        if other_ref == ref or (len(parts) >= 2 and parts[0].startswith("credit-card") and str(card.id) in parts[1:]):
            return "possible_card_duplicate", entry.id
    bank_candidates = (journal.join(JournalLine)
                       .filter(JournalLine.account_id == cash.id, side_bank == amount,
                               JournalEntry.transaction_date >= first, JournalEntry.transaction_date < last).all())
    for entry in bank_candidates:
        alt = re.fullmatch(r"credit-card-payment:(\d+)", entry.related_reference or "")
        if not (payment and alt and int(alt[1]) != card.id):
            return "possible_bank_duplicate", entry.id

    bank_opening = (journal.filter(or_(JournalEntry.related_reference == f"opening-bank-account:{bank.id}",
                                        JournalEntry.related_reference == f"bank-account:{bank.id}"))
                    .order_by(JournalEntry.transaction_date, JournalEntry.id).first())
    if bank_opening is None:
        return "bank_opening_unverified", None
    stamp = datetime.combine(bank_day, time(12), SAUDI)
    card_is_historical = bank_day < aware(card.auto_statement_started_at).astimezone(SAUDI).date()
    bank_is_historical = bank_day < aware(bank_opening.transaction_date).astimezone(SAUDI).date()
    if not card_is_historical:
        return "verified_after_checkpoint", {
            "current_card_balance": str(card.current_balance),
            "bank_anchor": bank_opening.transaction_date.date().isoformat(),
        }
    card_before = card.current_balance
    ledger = LedgerService(db)
    label = f"SNB {suffix} · payment to 1943" if payment else f"1943 · transfer to SNB {suffix}"
    entry = ledger.post(user_id=card.user_id, transaction_date=stamp, description=label,
                        related_reference=ref, lines=[_line(cash, signed), _line(liability, -signed)])
    if card_is_historical:
        ledger.post(user_id=card.user_id, transaction_date=aware(checkpoint.transaction_date),
                    related_reference=f"opening-credit-card:{card.id}:statement-aug-nov:{index}",
                    description=f"1943 · opening reconciliation · JE-{entry.id}",
                    lines=[_line(liability, signed), _line(equity, -signed)])
    else:
        card.current_balance += signed
    if bank_is_historical:
        ledger.post(user_id=card.user_id, transaction_date=aware(bank_opening.transaction_date),
                    related_reference=f"opening-bank-account-adjustment:{bank.id}:snb1943-aug-nov:{index}",
                    description=f"SNB {suffix} · opening reconciliation · JE-{entry.id}",
                    lines=[_line(cash, -signed), _line(equity, signed)])
    else:
        bank.current_balance += signed
    if card_is_historical and card.current_balance != card_before:
        raise ValueError("Historical posting changed card balance.")
    linked = _queue(db, entry, suffix, bank_day, amount, payment)
    db.commit()
    return "posted", [entry.id, linked, card_is_historical]


def reconcile_snb_1943_opening_and_followup(engine):
    return run_approved_queue(engine, PLAN, _process)
