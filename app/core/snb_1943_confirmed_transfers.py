"""Post only card movements verified on both supplied statements."""

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
import re

from sqlalchemy import or_

from app.accounting.models import Account, JournalEntry, JournalLine
from app.accounting.models.credit_card_account import CreditCardAccount
from app.accounting.schemas.journal import JournalLineInput
from app.accounting.services.account_resolver import AccountResolver
from app.accounting.services.card_statement_service import SAUDI, aware
from app.accounting.services.ledger_service import LedgerService
from app.core.approved_bank_queue_reconciliation import _bank, run_approved_queue
from app.core.approved_non_card_transfers import _close_draft
from app.core.snb_1943_statement_audit import STATEMENT
from app.document_imports.models import ImportBatch, ImportedOperation
from app.mobile_bridge.parser import is_sensitive_authentication_message, parse_financial_message
from app.mobile_bridge.senders import sender_group

# Values come from the debit/credit in the card statement and its other bank
# statement, never from another ledger entry with the same amount alone.
PLAN = {
    1: ((4, 'D360', '6042', '2026-01-03', (3746,)), None),
    6: ((3, 'SNB', '2305', '2026-01-07', (3777,)), None),
    7: ((3, 'SNB', '2305', '2026-01-12', (3817,)), None),
    10: ((3, 'SNB', '2305', '2026-01-17', (3874,)), None),
    11: ((3, 'SNB', '2305', '2026-02-15', (4058,)), None),
    12: ((3, 'SNB', '2305', '2026-02-15', (4060,)), None),
    18: ((3, 'SNB', '2305', '2026-03-02', (4172,)), None),
    19: ((3, 'SNB', '2305', '2026-03-03', (4178,)), None),
    23: ((3, 'SNB', '2305', '2026-03-12', (4239,)), None),
    24: ((3, 'SNB', '2305', '2026-03-12', (4237,)), None),
    27: ((3, 'SNB', '2305', '2026-03-15', (4258,)), None),
    28: ((3, 'SNB', '2305', '2026-04-14', (4513,)), None),
    34: ((3, 'SNB', '2305', '2026-04-16', (4540,)), None),
    36: ((2, 'SNB', '7304', '2026-05-19', (4845,)), None),
    41: ((2, 'SNB', '7304', '2026-05-20', ()), None),
    42: ((2, 'SNB', '7304', '2026-05-20', (4860,)), None),
    43: ((2, 'SNB', '7304', '2026-05-20', (4857,)), None),
    45: ((2, 'SNB', '7304', '2026-05-21', (4870,)), None),
    47: ((2, 'SNB', '7304', '2026-05-21', (4868,)), None),
    54: ((2, 'SNB', '7304', '2026-06-12', (5016,)), None),
    59: ((2, 'SNB', '7304', '2026-06-15', (5041,)), None),
    60: ((2, 'SNB', '7304', '2026-06-16', (5052,)), None),
    61: ((2, 'SNB', '7304', '2026-06-16', (5055,)), None),
    62: ((2, 'SNB', '7304', '2026-06-16', (5054,)), None),
    67: ((2, 'SNB', '7304', '2026-07-13', (5277,)), None),
    72: ((2, 'SNB', '7304', '2026-07-15', ()), None),
    74: ((2, 'SNB', '7304', '2026-07-15', ()), None),
    81: ((2, 'SNB', '7304', '2026-07-16', (5317,)), None),
    84: ((3, 'SNB', '2305', '2026-07-18', (5346,)), None),
}


def _line(account, signed_debit):
    return JournalLineInput(account_id=account.id, debit=max(signed_debit, Decimal("0")),
                            credit=max(-signed_debit, Decimal("0")))


def _link_confirmed_draft(db, user_id, draft_id, entry, bank_suffix, bank_day, amount, payment):
    draft = (db.query(ImportedOperation).join(ImportBatch)
             .filter(ImportedOperation.id == draft_id, ImportBatch.user_id == user_id,
                     ImportBatch.status != "REMOVED")
             .with_for_update(of=ImportedOperation).one_or_none())
    if draft is None or draft.status != "PENDING" or draft.posting_reference or draft.posted_at:
        return
    parts = (draft.source_text or "").split(" | ", 3)
    if len(parts) != 4:
        return
    sender, body = parts[1], parts[3]
    if sender_group(sender) != "snb" or is_sensitive_authentication_message(body):
        return
    if not re.search(r"(?<!\d)1943(?!\d)", body):
        return
    marker = "D360" if bank_suffix == "6042" else bank_suffix
    if marker.casefold() not in body.casefold():
        return
    try:
        stamp = aware(datetime.fromisoformat(draft.transaction_date or ""))
    except ValueError:
        return
    parsed = parse_financial_message(sender, body, stamp)
    if not parsed or parsed.amount != amount or stamp.astimezone(SAUDI).date() != bank_day:
        return
    if payment != (parsed.operation_type == "Card payment"):
        return
    if not payment and bank_suffix != "6042" and not re.match(r"\s*سحب من بطاقة", body):
        return
    _close_draft(db, draft, entry)
    # The existing link helper commits within this reconciliation transaction.
    draft.operation_type = "Card payment" if payment else "Transfer"
    db.flush()


def _link_d360_receipt(db, user_id, entry):
    matches = (db.query(ImportedOperation).join(ImportBatch)
               .filter(ImportBatch.user_id == user_id, ImportBatch.status != "REMOVED",
                       ImportedOperation.status == "PENDING", ImportedOperation.posting_reference.is_(None),
                       ImportedOperation.posted_at.is_(None), ImportedOperation.currency == "SAR",
                       ImportedOperation.amount == Decimal("5000.00"),
                       ImportedOperation.transaction_date.startswith("2026-01-03"),
                       ImportedOperation.source_text.contains("1943"),
                       ImportedOperation.source_text.contains("6042"),
                       ImportedOperation.source_text.ilike("%mastercard%"))
               .with_for_update(of=ImportedOperation).all())
    for draft in matches:
        parts = (draft.source_text or "").split(" | ", 3)
        if len(parts) == 4 and sender_group(parts[1]) == "d360" and not is_sensitive_authentication_message(parts[3]):
            _close_draft(db, draft, entry)


def _post(db, index, evidence, _unused):
    bank_id, provider, suffix, bank_date, draft_ids = evidence
    anchor = _bank(db, 2, "SNB", "7304")
    if anchor is None:
        return "owner_unverified", None
    bank = _bank(db, bank_id, provider, suffix, anchor.user_id)
    card = (db.query(CreditCardAccount)
            .filter_by(user_id=anchor.user_id, last4="1943", currency_code="SAR", is_active=True)
            .with_for_update().one_or_none())
    if bank is None or card is None or sender_group(card.issuer_bank) != "snb":
        return "account_unverified", None

    journal = db.query(JournalEntry).filter(JournalEntry.user_id == card.user_id)
    resolver = AccountResolver(db)
    liability = resolver.get_by_code(2110)
    cash = resolver.get_by_code(1120)
    equity = resolver.get_by_code(3150)
    date_text, _, value = STATEMENT[index - 1]
    card_day = date.fromisoformat(date_text)
    bank_day = date.fromisoformat(bank_date)
    signed = Decimal(value)
    quantity = 2 if index in {72, 74} else 1
    amount = abs(signed)
    payment = signed < 0
    baseline = aware(card.auto_statement_started_at) if card.auto_statement_started_at else None
    card_opening = (journal.join(JournalLine)
                    .filter(JournalEntry.related_reference.in_((f"opening-credit-card:{card.id}", f"credit-card:{card.id}")),
                            JournalLine.account_id == liability.id, JournalLine.credit == Decimal("99797.44"))
                    .one_or_none())
    if (baseline is None or card_opening is None
            or aware(card_opening.transaction_date).astimezone(SAUDI).date() != date(2026, 9, 10)
            or card_day >= min(date(2026, 9, 10), baseline.astimezone(SAUDI).date())):
        return "card_opening_unverified", None

    marker = f"opening-credit-card:{card.id}:snb1943:"
    settlements = [f"{marker}{row}" for row in range(index, index + quantity)]
    prior = journal.filter(JournalEntry.related_reference.in_(settlements)).all()
    if prior:
        if len(prior) != quantity:
            return "partial_batch", len(prior)
        if quantity == 1 and draft_ids:
            pointer = re.search(r"\bJE-(\d+)$", prior[0].description)
            if pointer:
                ref = f"credit-card-payment:{card.id}" if payment else f"credit-card-cash-advance:{card.id}:bank:{bank.id}"
                side = JournalLine.debit if payment else JournalLine.credit
                entry = (journal.join(JournalLine)
                         .filter(JournalEntry.id == int(pointer[1]), JournalEntry.related_reference == ref,
                                 JournalLine.account_id == liability.id, side == amount).one_or_none())
                if entry:
                    for draft_id in draft_ids:
                        _link_confirmed_draft(db, card.user_id, draft_id, entry, suffix, bank_day, amount, payment)
                    if index == 1:
                        _link_d360_receipt(db, card.user_id, entry)
        return "already_posted", len(prior)

    # A bank-only entry of the same direction and amount can already represent
    # the other leg. Leave it for review except an identified payment of a
    # different card, which the bank statement records as a distinct movement.
    first = datetime.combine(bank_day - timedelta(days=1), time.min, SAUDI)
    last = datetime.combine(card_day + timedelta(days=2), time.min, SAUDI)
    cash_side = JournalLine.credit if payment else JournalLine.debit
    card_side = JournalLine.debit if payment else JournalLine.credit
    cash_matches = (journal.join(JournalLine)
                    .filter(JournalLine.account_id == cash.id, cash_side == amount,
                            JournalEntry.transaction_date >= first, JournalEntry.transaction_date < last).all())
    for possible in cash_matches:
        ref = possible.related_reference or ""
        other_card_payment = re.fullmatch(r"credit-card-payment:(\d+)", ref)
        if not (payment and other_card_payment and int(other_card_payment[1]) != card.id):
            return "bank_side_candidate", possible.id

    card_matches = (journal.join(JournalLine)
                    .filter(JournalLine.account_id == liability.id, card_side == amount,
                            JournalEntry.transaction_date >= first, JournalEntry.transaction_date < last)
                    .all())
    for possible in card_matches:
        ref = possible.related_reference or ""
        parts = ref.split(":")
        if len(parts) >= 2 and parts[0].startswith("credit-card") and parts[1] == str(card.id):
            return "card_side_candidate", possible.id

    opening = (journal.filter(or_(JournalEntry.related_reference == f"opening-bank-account:{bank.id}",
                                 JournalEntry.related_reference == f"bank-account:{bank.id}"))
               .order_by(JournalEntry.transaction_date, JournalEntry.id).first())
    if opening is None:
        # D360's supplied annual statement shows a zero January 1 opening,
        # so WealthOS has no initial journal for this account. The first
        # movement is the matching Mastercard credit, verified in both
        # statements and the bank message identifying cards and account.
        if (index, bank_id, suffix, bank_day, signed) != (1, 4, "6042", date(2026, 1, 3), Decimal("5000.00")):
            return "bank_opening_unverified", None
        bank_opening_at = datetime(2026, 1, 1, tzinfo=SAUDI)
    else:
        bank_opening_at = aware(opening.transaction_date)
    bank_is_historical = bank_day < bank_opening_at.astimezone(SAUDI).date()

    timestamp = datetime.combine(bank_day, time(12), SAUDI)
    ledger = LedgerService(db)
    posted = []
    balance_before = card.current_balance
    for offset, settlement in enumerate(settlements):
        ref = f"credit-card-payment:{card.id}" if payment else f"credit-card-cash-advance:{card.id}:bank:{bank.id}"
        label = (f"{provider} {suffix} · payment to 1943" if payment else f"1943 · transfer to {provider} {suffix}")
        entry = ledger.post(user_id=card.user_id, transaction_date=timestamp, description=label,
                            related_reference=ref, lines=[_line(cash, signed), _line(liability, -signed)])
        ledger.post(user_id=card.user_id, transaction_date=aware(card_opening.transaction_date),
                    description=f"1943 · opening reconciliation · JE-{entry.id}",
                    related_reference=settlement, lines=[_line(liability, signed), _line(equity, -signed)])
        if bank_is_historical:
            ledger.post(user_id=card.user_id, transaction_date=bank_opening_at,
                        description=f"{provider} {suffix} · opening reconciliation · JE-{entry.id}",
                        related_reference=f"opening-bank-account-adjustment:{bank.id}:snb1943:{index + offset}",
                        lines=[_line(cash, -signed), _line(equity, signed)])
        else:
            bank.current_balance += signed
        posted.append(entry.id)
        for draft_id in draft_ids:
            _link_confirmed_draft(db, card.user_id, draft_id, entry, suffix, bank_day, amount, payment)
        if index == 1:
            _link_d360_receipt(db, card.user_id, entry)
    if card.current_balance != balance_before:
        raise ValueError("Historical reconciliation changed card balance.")
    db.commit()
    return "posted", posted


def reconcile_snb_1943_confirmed_transfers(database_engine):
    return run_approved_queue(database_engine, PLAN, _post)
