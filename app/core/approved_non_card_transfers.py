"""Reconcile individually verified bank transfers without touching card entries."""

from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal

from app.accounting.application.transfer_service import TransferService
from app.accounting.models import Account, JournalEntry, JournalLine
from app.accounting.schemas.transfer import TransferRequest
from app.core.approved_bank_queue_reconciliation import _bank, run_approved_queue
from app.core.models.user import User
from app.document_imports.models import ImportBatch, ImportedOperation
from app.mobile_bridge.parser import amount_from_evidence, is_sensitive_authentication_message
from app.mobile_bridge.senders import sender_group


_SAUDI = timezone(timedelta(hours=3))
_BANKS = {2: ("SNB", "7304"), 3: ("SNB", "2305"), 4: ("D360", "6042"),
          10: ("BSF", "0202"), 13: ("alrajhi", "1168")}
_NEW_TRANSFERS = {
    3430: (4, 13, "D360 6042 to Al Rajhi 1168 · bank statement ref 8751"),
    3463: (13, 10, "Al Rajhi 1168 to BSF 0202 · matched outgoing and incoming notices"),
    3493: (2, 10, "SNB 7304 to BSF 0202 · verified in salary account statement"),
    4150: (2, 3, "SNB 7304 to SNB 2305 · verified in both account statements"),
    4340: (4, 13, "D360 6042 to Al Rajhi 1168 · bank statement ref 8260"),
}
# For these outgoing statement lines the available draft is the separately credited
# incoming leg. Record the outgoing leg on its own, using the bank trace for retries.
_STATEMENT_TRANSFERS = {
    -9243: (13, "2026-05-07T17:59:00+03:00", "1000.00", "9243"),
    -3822: (13, "2026-08-14T20:49:00+03:00", "300.00", "3822"),
    -1356: (3, "2026-08-22T17:36:00+03:00", "2000.00", "1356"),
}
# For links, the draft and journal must independently match their specific counterparty.
# Entries without a journal ID are statement-confirmed transfers approved for posting.
_PLAN = {
    3430: ("d360", "2026-02-27", "500.00", ("6042", "1168"), (), None),
    3463: ("bsf", "2026-10-20", "100.00", ("1168", "0202"), (), None),
    3493: ("bsf", "2026-10-26", "143.50", ("7304", "0202"), (), None),
    3764: ("d360", "2026-01-05", "900.00", ("6042", "0001"), ("6042", "0001"), 1132),
    3944: ("d360", "2026-01-27", "3000.00", ("6042", "1168"), ("6042", "1168"), 1130),
    4082: ("d360", "2026-02-17", "90.00", ("6042", "1168"), ("6042", "1168"), 1141),
    4089: ("d360", "2026-02-18", "68.00", ("6042", "1168"), ("6042", "1168"), 1142),
    4137: ("d360", "2026-02-25", "1050.00", ("6042", "1168"), ("6042", "1168"), 1135),
    4150: ("snb", "2026-02-28", "5884.89", ("من 7304", "إلى 2305"), (), None),
    4162: ("d360", "2026-03-01", "1200.00", ("6042", "0001"), ("6042", "0001"), 1136),
    4163: ("d360", "2026-03-01", "4260.00", ("6042", "1168"), ("6042", "1168"), 1137),
    4340: ("d360", "2026-03-23", "1000.00", ("6042", "1168"), (), None),
    2442: ("bsf", "2026-11-14", "45.00", ("6042", "0202"), ("6042", "0202"), 814),
    2443: ("bsf", "2026-11-14", "800.00", ("7001", "0202"), ("7001", "0202"), 1048),
    2448: ("bsf", "2026-11-10", "95.87", ("7001", "0202"), ("7001", "0202"), 1076),
    2449: ("bsf", "2026-11-08", "38.28", ("7001", "0202"), ("7001", "0202"), 1075),
    2484: ("neo", "2026-11-13", "200.00", ("2305", "5500"), ("2305", "5500"), 770),
    2489: ("neo", "2026-11-14", "436.62", ("2305", "5500"), ("2305", "5500"), 771),
    2393: ("bsf", "2026-11-28", "21.94", ("wadaie", "0202"), ("wadaie", "0202"), 858),
    2400: ("bsf", "2026-11-25", "5.77", ("wadaie", "0202"), ("wadaie", "0202"), 859),
    2403: ("bsf", "2026-11-24", "28.54", ("wadaie", "0202"), ("wadaie", "0202"), 860),
    2422: ("bsf", "2026-11-22", "1000.00", ("wadaie", "0202"), ("wadaie", "0202"), 861),
    2428: ("bsf", "2026-11-21", "3000.00", ("wadaie", "0202"), ("wadaie", "0202"), 862),
    3222: ("sab", "2026-09-07", "8499.00", ("7001", "0202"), ("7001", "0202"), 1055),
    4704: ("jazirabank", "2026-05-05", "7796.57", ("7001",), ("aramco", "7001"), 1107),
    5676: ("jazirabank", "2026-08-30", "94.67", ("7001",), ("aramco", "7001"), 1109),
}


def _stamp(value):
    result = datetime.fromisoformat(value) if isinstance(value, str) else value
    return result if result.tzinfo is not None else result.replace(tzinfo=UTC)


def _close_draft(db, draft, entry):
    draft.status = "CONFIRMED"
    draft.operation_type = "Transfer"
    draft.posting_reference = entry.related_reference
    draft.matched_entity_type = "journal_entry"
    draft.matched_entity_id = entry.id
    draft.posted_at = datetime.now(UTC)
    db.flush()
    if not db.query(ImportedOperation.id).filter_by(batch_id=draft.batch_id, status="PENDING").first():
        draft.batch.status = "COMPLETED"
    db.commit()


def _possible_duplicate(journal, day, amount):
    start = datetime.combine(day, time.min, _SAUDI)
    return (journal.join(JournalLine)
            .filter(JournalEntry.transaction_date >= start - timedelta(days=1),
                    JournalEntry.transaction_date < start + timedelta(days=2),
                    JournalLine.debit == amount).first())


def _process(db, operation_id, instructions, _fingerprint):
    group, date_iso, value, draft_markers, ledger_markers, entry_id = instructions
    anchor = _bank(db, 2, "SNB", "7304")
    if anchor is None:
        return "unverified_owner", None
    uid = anchor.user_id
    db.query(User.id).filter(User.id == uid).with_for_update().one()
    draft = (db.query(ImportedOperation).join(ImportBatch)
             .filter(ImportBatch.user_id == uid, ImportBatch.status != "REMOVED",
                     ImportedOperation.id == operation_id)
             .with_for_update(of=ImportedOperation).one_or_none())
    if draft is None:
        return "missing", None
    if draft.status != "PENDING" or draft.posting_reference or draft.posted_at:
        return "already_reviewed", draft.matched_entity_id
    if draft.currency != "SAR" or not draft.transaction_date:
        return "unverified_draft", None
    source = (draft.source_text or "").split(" | ", 3)
    sender, body = (source[1], source[3]) if len(source) == 4 else ("", "")
    day = date.fromisoformat(date_iso)
    stamp = _stamp(draft.transaction_date)
    amount = Decimal(value)
    if (sender_group(sender) != group or is_sensitive_authentication_message(body)
            or stamp.astimezone(_SAUDI).date() != day or draft.amount != amount
            or any(marker not in body.casefold() for marker in draft_markers)
            or amount_from_evidence(draft.source_text, draft.description) != amount):
        return "unverified_evidence", None
    # Explicitly protect the card activity, including settlement and cashback notifications.
    if draft.operation_type not in {"Transfer", "Income"}:
        return "unverified_type", None
    if group in {"d360", "sab"} and "صادر" not in body:
        return "unverified_direction", None
    if group in {"bsf", "neo", "jazirabank"} and "وارد" not in body:
        return "unverified_direction", None

    journal = db.query(JournalEntry).filter(JournalEntry.user_id == uid)
    if entry_id is not None:
        current = journal.filter(JournalEntry.id == entry_id).one_or_none()
        if (current is None or not (current.related_reference or "").startswith("account-transfer:")
                or _stamp(current.transaction_date).astimezone(_SAUDI).date() != day
                or any(marker not in current.description.casefold() for marker in ledger_markers)):
            return "unverified_ledger_match", entry_id
        postings = (db.query(JournalLine, Account.code).join(Account, Account.id == JournalLine.account_id)
                    .filter(JournalLine.journal_entry_id == current.id).all())
        if (not postings or any(code not in {1120, 1130, 1160, 1390} for line, code in postings)
                or sum(line.debit for line, _ in postings) != amount
                or sum(line.credit for line, _ in postings) != amount):
            return "unverified_ledger_amount", entry_id
        _close_draft(db, draft, current)
        return "linked", entry_id

    possible = _possible_duplicate(journal, day, amount)
    if possible is not None:
        return "possible_duplicate", possible.id
    source_id, destination_id, description = _NEW_TRANSFERS[operation_id]
    src = _bank(db, source_id, *_BANKS[source_id], uid)
    dst = _bank(db, destination_id, *_BANKS[destination_id], uid)
    if src is None or dst is None:
        return "unverified_bank", None
    entry = TransferService(db, uid).execute(TransferRequest(
        from_account_code=1120, to_account_code=1120, from_bank_account_id=src.id,
        to_bank_account_id=dst.id, imported_operation_id=draft.id,
        amount=amount, transaction_date=stamp,
        description=description,
    ), auto_commit=False)
    _close_draft(db, draft, entry)
    return "posted", entry.id


def _post_statement_transfer(db, _operation_id, instructions, _fingerprint):
    destination_id, date_iso, value, trace = instructions
    anchor = _bank(db, 2, "SNB", "7304")
    if anchor is None:
        return "unverified_owner", None
    uid = anchor.user_id
    db.query(User.id).filter(User.id == uid).with_for_update().one()
    stamp = _stamp(date_iso)
    day = stamp.astimezone(_SAUDI).date()
    amount = Decimal(value)
    reference = f"account-transfer:d360-statement:6042:{day}:{trace}"
    journal = db.query(JournalEntry).filter(JournalEntry.user_id == uid)
    current = journal.filter(JournalEntry.related_reference == reference).one_or_none()
    if current is not None:
        return "already_reviewed", current.id
    possible = _possible_duplicate(journal, day, amount)
    if possible is not None:
        return "possible_duplicate", possible.id
    src = _bank(db, 4, *_BANKS[4], uid)
    dst = _bank(db, destination_id, *_BANKS[destination_id], uid)
    if src is None or dst is None:
        return "unverified_bank", None
    entry = TransferService(db, uid).execute(TransferRequest(
        from_account_code=1120, to_account_code=1120, from_bank_account_id=src.id,
        to_bank_account_id=dst.id, amount=amount, transaction_date=stamp,
        description=f"D360 6042 to {dst.bank_name} {_BANKS[destination_id][1]} · statement ref {trace}",
    ), auto_commit=False)
    entry.related_reference = reference
    db.commit()
    return "posted", entry.id


def reconcile_approved_non_card_transfers(engine):
    matched = run_approved_queue(engine, {k: (v, None) for k, v in _PLAN.items()}, _process)
    statements = run_approved_queue(
        engine, {k: (v, None) for k, v in _STATEMENT_TRANSFERS.items()}, _post_statement_transfer,
    )
    return {**matched, **statements}
