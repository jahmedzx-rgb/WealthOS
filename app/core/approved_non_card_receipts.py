"""Reconcile the approved statement-backed Ejar and Sanabil cash receipts."""

from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal

from sqlalchemy import func

from app.accounting.models import BankAccount, JournalEntry, JournalLine
from app.accounting.schemas.income import IncomeRequest
from app.accounting.services.account_resolver import AccountResolver
from app.accounting.services.income_service import IncomeService
from app.core.approved_bank_queue_reconciliation import _bank, run_approved_queue
from app.core.models.user import User
from app.document_imports.models import ImportBatch, ImportedOperation
from app.investing.models.investment_platform import InvestmentPlatform
from app.mobile_bridge.parser import amount_from_evidence, is_sensitive_authentication_message
from app.mobile_bridge.senders import sender_group


_SAUDI = timezone(timedelta(hours=3))
_SANABIL = {
    -20261005: ("2026-10-05", "2.48", 3),
    -20261006: ("2026-10-06", "2.49", 3),
    -20261007: ("2026-10-07", "2.49", 3),
    -20261008: ("2026-10-08", "8.96", 2),
    -20261009: ("2026-10-09", "8.94", 2),
    -20261010: ("2026-10-10", "8.92", 2),
    -20261011: ("2026-10-11", "8.92", 1),
}
# Ejar notice date, the independent SAB receipt timestamp, and any pending SAB notice.
_RENT = {
    4468: ("2026-04-09", "2026-04-12T09:57:38+03:00", None),
    6059: ("2026-10-23", "2026-10-27T02:44:34+03:00", 6086),
}
_AFAQ_DISTRIBUTION = {2636: ("2026-11-30T15:00:12+03:00", "44.95")}


def _owner(db):
    anchor = _bank(db, 2, "SNB", "7304")
    if anchor is None:
        return None
    db.query(User.id).filter(User.id == anchor.user_id).with_for_update().one()
    return anchor.user_id


def _receipts(db, user_id, cash_id, amount, start, end):
    return (db.query(JournalEntry).join(JournalLine)
            .filter(JournalEntry.user_id == user_id, JournalLine.account_id == cash_id,
                    JournalLine.debit == amount, JournalEntry.transaction_date >= start,
                    JournalEntry.transaction_date < end).all())


def _is_income(db, entry, income_account_id, amount):
    return db.query(JournalLine.id).filter_by(
        journal_entry_id=entry.id, account_id=income_account_id, credit=amount,
    ).first() is not None


def _draft(db, user_id, row_id):
    return (db.query(ImportedOperation).join(ImportBatch)
            .filter(ImportBatch.user_id == user_id, ImportBatch.status != "REMOVED", ImportedOperation.id == row_id)
            .with_for_update(of=ImportedOperation).one_or_none())


def _matches_notice(draft, sender_name, day, amount, markers):
    if draft is None or draft.amount != amount or draft.currency != "SAR" or not draft.transaction_date:
        return False
    parts = (draft.source_text or "").split(" | ", 3)
    if len(parts) != 4 or sender_group(parts[1]) != sender_name:
        return False
    body = parts[3]
    stamp = datetime.fromisoformat(draft.transaction_date)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return (stamp.astimezone(_SAUDI).date() == day and not is_sensitive_authentication_message(body)
            and all(marker in body for marker in markers)
            and amount_from_evidence(draft.source_text, draft.description) == amount)


def _confirm(draft, entry):
    if draft.status == "PENDING" and not draft.posting_reference and not draft.posted_at:
        draft.status = "CONFIRMED"
        draft.posting_reference = entry.related_reference or f"journal-entry:{entry.id}"
        draft.matched_entity_type = "journal_entry"
        draft.matched_entity_id = entry.id
        draft.posted_at = datetime.now(UTC)


def _sanabil(db, _operation_id, instructions, _fingerprint):
    date_iso, value, statement_page = instructions
    uid = _owner(db)
    if uid is None:
        return "unverified_owner", None
    bank = _bank(db, 21, "D360", "8206", uid)
    if bank is None:
        return "unverified_savings_account", None
    amount = Decimal(value)
    start = datetime.combine(date.fromisoformat(date_iso), time.min, _SAUDI)
    reference = f"bank-income:{bank.id}:sanabil-statement:{date_iso}"
    accounts = AccountResolver(db)
    exact = _receipts(db, uid, accounts.get_bank_account().id, amount, start, start + timedelta(days=1))
    for entry in exact:
        if entry.related_reference == reference:
            return "already_reviewed", entry.id
    confirmed = [
        entry for entry in exact
        if _is_income(db, entry, accounts.get_interest_income_account().id, amount)
        and ((entry.related_reference or "").startswith(f"bank-income:{bank.id}:")
             or "8206" in entry.description
             or "sanabil" in entry.description.casefold())
    ]
    if len(confirmed) == 1:
        return "matched_existing", confirmed[0].id
    if exact:
        return "possible_duplicate", [entry.id for entry in exact]
    entry = IncomeService(db, uid).execute(IncomeRequest(
        income_source="INTEREST", destination_account_code=1120, destination_bank_account_id=bank.id,
        amount=amount, transaction_date=start, linked_source=reference,
        description=f"D360 8206 · Sanabil savings profit · statement page {statement_page}",
    ))
    return "posted", entry.id


def _rent(db, operation_id, instructions, _fingerprint):
    notice_day_iso, receipt_iso, bank_notice_id = instructions
    uid = _owner(db)
    if uid is None:
        return "unverified_owner", None
    bank = (db.query(BankAccount).filter(
        BankAccount.user_id == uid, BankAccount.currency_code == "SAR",
        BankAccount.account_identifier.endswith("7001"),
        func.lower(BankAccount.bank_name).in_(("sab", "sabb", "saudi awwal bank")),
    ).with_for_update().one_or_none())
    if bank is None:
        return "unverified_sab_account", None
    notice = _draft(db, uid, operation_id)
    if notice and (notice.status != "PENDING" or notice.posting_reference or notice.posted_at):
        return "already_reviewed", notice.matched_entity_id
    amount = Decimal("17000.00")
    notice_day = date.fromisoformat(notice_day_iso)
    if not _matches_notice(notice, "ejar", notice_day, amount, ("7001", "3367")):
        return "unverified_ejar_notice", None
    stamp = datetime.fromisoformat(receipt_iso)
    receipt_day = stamp.astimezone(_SAUDI).date()
    bank_notice = _draft(db, uid, bank_notice_id) if bank_notice_id else None
    if bank_notice_id and not _matches_notice(bank_notice, "sab", receipt_day, amount, ("882", "RJHISARI")):
        return "unverified_bank_notice", None

    accounts = AccountResolver(db)
    begin = datetime.combine(notice_day, time.min, _SAUDI)
    end = datetime.combine(receipt_day + timedelta(days=2), time.min, _SAUDI)
    booked = _receipts(db, uid, accounts.get_bank_account().id, amount, begin, end)
    reference = f"bank-income:{bank.id}:ejar-contract-3367:{receipt_day}"
    matching = [entry for entry in booked
                if _is_income(db, entry, accounts.get_rental_income_account().id, amount)]
    if len(matching) == 1 and (_stamp_day(matching[0].transaction_date) == receipt_day
                               or matching[0].related_reference == reference):
        entry = matching[0]
        result = "linked"
    elif booked:
        return "possible_duplicate", [entry.id for entry in booked]
    else:
        entry = IncomeService(db, uid).execute(IncomeRequest(
            income_source="RENTAL", destination_account_code=1120, destination_bank_account_id=bank.id,
            amount=amount, transaction_date=stamp, linked_source=reference,
            description="Ejar rental receipt · contract 3367 · SAB 7001",
        ))
        result = "posted"
    _confirm(notice, entry)
    if bank_notice is not None:
        _confirm(bank_notice, entry)
    db.commit()
    return result, entry.id


def _stamp_day(stamp):
    return (stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC)).astimezone(_SAUDI).date()


def _afaq_distribution(db, operation_id, instructions, _fingerprint):
    stamp_iso, value = instructions
    uid = _owner(db)
    if uid is None:
        return "unverified_owner", None
    draft = _draft(db, uid, operation_id)
    if draft and (draft.status != "PENDING" or draft.posting_reference or draft.posted_at):
        return "already_reviewed", draft.matched_entity_id
    stamp = datetime.fromisoformat(stamp_iso)
    day = stamp.astimezone(_SAUDI).date()
    amount = Decimal(value)
    if not _matches_notice(draft, "afaqcapital", day, amount, ("توزيعات نقدية", "مدفوع", "8820")):
        return "unverified_afaq_notice", None
    platform = (db.query(InvestmentPlatform)
                .filter_by(user_id=uid, currency_code="SAR", is_active=True)
                .filter(func.upper(InvestmentPlatform.code) == "AFAQ")
                .with_for_update().one_or_none())
    if platform is None:
        return "unverified_afaq_wallet", None

    accounts = AccountResolver(db)
    start = datetime.combine(day, time.min, _SAUDI)
    reference = f"investment-platform-income:{platform.id}:afaq-madfou:{day}"
    booked = _receipts(db, uid, accounts.get_brokerage_cash_account().id, amount,
                       start - timedelta(days=1), start + timedelta(days=2))
    matching = [
        entry for entry in booked
        if _is_income(db, entry, accounts.get_dividend_income_account().id, amount)
        and (entry.related_reference == reference
             or (_stamp_day(entry.transaction_date) == day
                 and any(marker in entry.description.casefold() for marker in ("afaq", "آفاق"))))
    ]
    if len(matching) == 1:
        entry, result = matching[0], "linked"
    elif booked:
        return "possible_duplicate", [entry.id for entry in booked]
    else:
        before = platform.cash_balance
        entry = IncomeService(db, uid).execute(IncomeRequest(
            income_source="DIVIDEND", destination_account_code=1130,
            destination_investment_platform_id=platform.id, amount=amount, transaction_date=stamp,
            linked_source=reference, description="Afaq Capital · Madfou fund cash distribution",
        ))
        if platform.cash_balance != before + amount:
            raise ValueError("Afaq distribution did not reconcile to platform cash.")
        result = "posted"
    _confirm(draft, entry)
    db.commit()
    return result, entry.id


def reconcile_approved_non_card_receipts(engine):
    savings = run_approved_queue(engine, {key: (value, None) for key, value in _SANABIL.items()}, _sanabil)
    rent = run_approved_queue(engine, {key: (value, None) for key, value in _RENT.items()}, _rent)
    afaq = run_approved_queue(
        engine, {key: (value, None) for key, value in _AFAQ_DISTRIBUTION.items()}, _afaq_distribution,
    )
    return {**savings, **rent, **afaq}
