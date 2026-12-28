"""Post only the individually approved Alinma and Al Rajhi review items."""

import logging
from datetime import UTC, datetime, time, timedelta, timezone
from hashlib import sha256

from app.accounting.application.transfer_service import TransferService
from app.accounting.models import BankAccount, JournalEntry, JournalLine
from app.accounting.models.credit_card_account import CreditCardAccount
from app.accounting.schemas.card_payment import CardPaymentRequest
from app.accounting.schemas.income import IncomeRequest
from app.accounting.schemas.transfer import TransferRequest
from app.accounting.services.card_payment_service import CardPaymentService
from app.accounting.services.income_service import IncomeService
from app.accounting.services.journal_integrity import AccountingSession
from app.accounting.services.period_lock import PeriodClosedError
from app.document_imports.models import ImportBatch, ImportedOperation


_REVIEWED = {
    2497: ("Card payment", "eaffc8ea823e38dce92be6cf1e112bf57ad6b1ab093d0cd2dfbbfafab336fe8d"),
    2529: ("Transfer", "62af009d6f9656e525555684cecb4001d7124bbbdc31ade00ad6c401ac4d376c"),
    2527: ("Income", "e339745c4a70802a36b03500f737ab747974069bb9b6fe4476d145c16bf351b3"),
    2525: ("Income", "6c9f92201892af4246e85b70486e93330a7a585f2530ea92d2044e7549f560b0"),
    6010: ("Income", "aacf6193c7b8aa157a189e04148d6c11396810fe6fe33d28da5bbde65293d3a6"),
    5885: ("Income", "c2be171a49165fe12d0a75e72dd1e6311e6846f93bf11a715b2d8077ca8705e9"),
    5751: ("Income", "6edeb4448e06706eac74a02abf462fe58e7882ed0247044bebc44f1857cfed3b"),
    5659: ("Income", "b7ef89ec8755f54f1fda09b0b05c7ed1339cf301d1049214a68fffee07afb6ad"),
    5446: ("Income", "733e1606476161829fc96152bb9dc65f76c80e0bcd924b75ec75c2152fd72825"),
    5344: ("Income", "00d46bfe4949e1577f3c7f90357bd249280c3a35022082b7af4b6be17b78631f"),
    5220: ("Income", "4de0d2c27a4ceefaad293d8ec75cd365106528e485fa65ff22961ef212d8239e"),
    5212: ("Income", "8f7c4ae59956239b4081727f3a6589aefec4fea83d068f668cbbf8d26ff88fe0"),
    4376: ("Ignore", "68eb15c4f8abe2ae58931de3a52b81e799d3ed8ef4883dd2e3fbe76e58f8a124"),
    4270: ("Ignore", "2fd186f19130582f15dd0236808c6184c08a5f63559ddfb5d87d161c7a62a419"),
    4210: ("Ignore", "ae809fc9980ec66fa0e08917237c67be2d4454bf360e82a42543ce1cf68da287"),
}
_SAUDI = timezone(timedelta(hours=3))


def _fingerprint(row):
    fields = (
        row.operation_type, row.currency, str(int(row.amount * 100)),
        row.transaction_date, row.description,
    )
    return sha256("\x1f".join(fields).encode()).hexdigest()


def _bank(db, bank_id, name, last4, user_id=None):
    query = db.query(BankAccount).filter(
        BankAccount.id == bank_id, BankAccount.bank_name.ilike(name),
        BankAccount.account_identifier.endswith(last4), BankAccount.currency_code == "SAR",
    )
    if user_id is not None:
        query = query.filter(BankAccount.user_id == user_id)
    return query.with_for_update().one_or_none()


def _process(db, operation_id, kind, fingerprint):
    rajhi = _bank(db, 13, "alrajhi", "1168")
    if rajhi is None:
        return "unverified_owner", None
    user_id = rajhi.user_id
    row = (db.query(ImportedOperation).join(ImportBatch)
           .filter(ImportBatch.user_id == user_id, ImportedOperation.id == operation_id)
           .with_for_update(of=ImportedOperation).one_or_none())
    if row is None or row.amount is None or not row.transaction_date or not row.currency:
        return "missing", None
    if row.status != "PENDING" or row.posting_reference is not None:
        return "already_reviewed", row.matched_entity_id
    if _fingerprint(row) != fingerprint:
        return "changed", None

    if kind == "Ignore":
        row.status = "IGNORED"
        entry = None
    else:
        stamp = datetime.fromisoformat(row.transaction_date)
        start = datetime.combine(stamp.astimezone(_SAUDI).date(), time.min, _SAUDI)
        # The same event can already be represented by the other bank's SMS.
        # Check debit lines even on journals without a display currency.
        already_booked = (db.query(JournalEntry.id).join(JournalLine)
                          .filter(JournalEntry.user_id == user_id,
                                  JournalEntry.transaction_date >= start - timedelta(days=1),
                                  JournalEntry.transaction_date < start + timedelta(days=2),
                                  JournalLine.debit == row.amount).first())
        if already_booked is not None:
            return "possible_duplicate", already_booked.id

        evidence = dict(amount=row.amount, transaction_date=stamp, description=row.description[:255])
        if kind == "Card payment":
            source = _bank(db, 7, "alinma", "1001", user_id)
            card = (db.query(CreditCardAccount).filter_by(
                id=8, user_id=user_id, last4="5952", currency_code="SAR", is_active=True,
            ).filter(CreditCardAccount.issuer_bank.ilike("alinma")).with_for_update().one_or_none())
            if source is None or card is None:
                return "unverified_account", None
            entry = CardPaymentService(db, user_id).execute(CardPaymentRequest(
                credit_card_id=card.id, bank_account_id=source.id,
                credit_card_account_code=2110, payment_account_code=1120, **evidence,
            ))
        elif kind == "Transfer":
            source = _bank(db, 2, "snb", "7304", user_id)
            if source is None:
                return "unverified_account", None
            entry = TransferService(db, user_id).execute(TransferRequest(
                from_account_code=1120, to_account_code=1120, from_bank_account_id=source.id,
                to_bank_account_id=rajhi.id, imported_operation_id=row.id, **evidence,
            ))
        else:
            entry = IncomeService(db, user_id).execute(IncomeRequest(
                income_source="OTHER", destination_account_code=1120, destination_bank_account_id=rajhi.id,
                linked_source=f"bank-income:{rajhi.id}:imported:{row.id}", **evidence,
            ))
        row.status = "CONFIRMED"
        row.posting_reference = entry.related_reference
        row.matched_entity_type = "journal_entry"
        row.matched_entity_id = entry.id
        row.posted_at = datetime.now(UTC)

    db.flush()
    if not db.query(ImportedOperation.id).filter_by(batch_id=row.batch_id, status="PENDING").first():
        row.batch.status = "COMPLETED"
    db.commit()
    return ("ignored", None) if entry is None else ("posted", entry.id)


def run_approved_queue(database_engine, reviewed, process):
    results = {}
    for operation_id, (instructions, fingerprint) in reviewed.items():
        try:
            # Posting services keep their ordinary commit and validation calls.
            # This outer transaction binds the journal and review status atomically.
            with database_engine.begin() as connection:
                with AccountingSession(bind=connection, autoflush=False, join_transaction_mode="rollback_only") as db:
                    results[operation_id] = process(db, operation_id, instructions, fingerprint)
        except (ValueError, PeriodClosedError) as exc:
            logging.getLogger("uvicorn.error").warning(
                "Approved bank draft %d left pending: %s", operation_id, exc,
            )
            results[operation_id] = ("blocked", None)
    return results


def reconcile_approved_bank_queue(database_engine):
    return run_approved_queue(database_engine, _REVIEWED, _process)
