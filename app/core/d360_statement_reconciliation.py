"""Post the D360 drafts whose statement amounts and counterparties were verified."""

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy.orm import Session

from app.accounting.models import BankAccount, JournalEntry
from app.accounting.schemas.journal import JournalLineInput
from app.accounting.services.account_resolver import AccountResolver
from app.accounting.services.ledger_service import LedgerService
from app.document_imports.models import ImportBatch, ImportedOperation
from app.mobile_bridge.parser import is_sensitive_authentication_message


_SAUDI_TIME = timezone(timedelta(hours=3))
_BANKS = {
    3: ("snb", "2305"),
    4: ("d360", "6042"),
    12: ("albilad", "0001"),
    13: ("alrajhi", "1168"),
    21: ("d360", "8206"),
}
# Imported message, statement date, amount, source bank, destination bank,
# statement reference suffix. Both accounts are owned and registered.
_TRANSFERS = (
    (3347, "2026-10-05", "1000.00", 4, 12, "5268"),
    (3349, "2026-10-29", "1100.00", 3, 4, "8717"),
    (3363, "2026-01-20", "14.14", 4, 3, "5843"),
    (3367, "2026-01-21", "52.75", 4, 3, "9997"),
    (3370, "2026-01-22", "2000.00", 4, 3, "6627"),
    (3372, "2026-01-26", "666.10", 4, 3, "7311"),
    (3375, "2026-01-27", "3000.00", 4, 13, "6051"),
    (3376, "2026-01-27", "15.15", 4, 3, "6902"),
    (3384, "2026-01-05", "900.00", 4, 12, "7536"),
    (3386, "2026-01-06", "42.73", 4, 3, "8848"),
    (3393, "2026-01-13", "10.64", 4, 3, "0844"),
    (3427, "2026-02-25", "1050.00", 4, 13, "4799"),
    (3432, "2026-03-01", "1200.00", 4, 12, "4472"),
    (3434, "2026-03-01", "4260.00", 4, 13, "8036"),
    (3443, "2026-02-12", "533.93", 4, 3, "5754"),
    (3444, "2026-02-15", "15949.26", 4, 3, "7550"),
    (3447, "2026-02-16", "1000.00", 4, 12, "3307"),
    (3452, "2026-02-17", "90.00", 4, 13, "6908"),
    (3455, "2026-02-18", "68.00", 4, 13, "7261"),
)
# Statement and SMS together confirm these categories.
_EXPENSES = (
    (3345, "2026-10-03", "1100.00", 21, 5940, "9829", "8209", "House maid expense"),
    (3350, "2026-10-29", "1100.00", 4, 5940, "9829", "6630", "House maid expense"),
    (3429, "2026-02-26", "3550.00", 4, 5340, "9940", "0789", "Vehicle maintenance"),
)
_RECEIPT = (3456, "2026-02-19", "3360.00", "2902")


def reconcile_d360_statement_drafts(db: Session) -> list[int]:
    lock = (db.query(BankAccount)
        .filter_by(id=4, currency_code="SAR")
        .filter(BankAccount.bank_name.ilike("D360"), BankAccount.account_identifier.endswith("6042"))
        .with_for_update()
        .one_or_none())
    if lock is None:
        return []
    user_id = lock.user_id
    banks = {4: lock}
    for bank_id, (bank_name, suffix) in _BANKS.items():
        if bank_id == 4:
            continue
        bank = (db.query(BankAccount)
            .filter(BankAccount.id == bank_id, BankAccount.user_id == user_id, BankAccount.currency_code == "SAR",
                    BankAccount.bank_name.ilike(bank_name), BankAccount.account_identifier.endswith(suffix))
            .with_for_update()
            .one_or_none())
        if bank is not None:
            banks[bank_id] = bank

    resolver = AccountResolver(db)
    cash = resolver.get_by_code(1120)
    ledger = LedgerService(db)
    posted = []

    def draft(id, day, amount, marker):
        row = (db.query(ImportedOperation)
            .join(ImportBatch, ImportBatch.id == ImportedOperation.batch_id)
            .filter(ImportedOperation.id == id, ImportBatch.user_id == user_id,
                    ImportedOperation.status == "PENDING", ImportedOperation.posting_reference.is_(None),
                    ImportedOperation.currency == "SAR", ImportedOperation.amount == amount)
            .with_for_update(of=ImportedOperation)
            .one_or_none())
        if row is None or not row.description.startswith("D360 Bank ·") or marker not in row.description:
            return None
        if is_sensitive_authentication_message(row.description) or is_sensitive_authentication_message(row.source_text):
            return None
        try:
            stamp = datetime.fromisoformat(row.transaction_date or "")
        except ValueError:
            return None
        if stamp.tzinfo is None or stamp.astimezone(_SAUDI_TIME).date().isoformat() != day:
            return None
        return row, stamp

    def record(id, day, value, marker, reference, label, operation_type, debit, credit, src=None, dst=None):
        amount = Decimal(value)
        matched = draft(id, day, amount, marker)
        if matched is None:
            return
        op, stamp = matched
        if db.query(JournalEntry).filter_by(user_id=user_id, related_reference=reference).first():
            return
        entry = ledger.post(
            user_id=user_id, description=label, transaction_date=stamp, related_reference=reference,
            lines=[
                JournalLineInput(account_id=debit.id, debit=amount),
                JournalLineInput(account_id=credit.id, credit=amount),
            ],
        )
        if src is not None:
            src.current_balance -= amount
        if dst is not None:
            dst.current_balance += amount
        op.operation_type = operation_type
        op.status = "CONFIRMED"
        op.posting_reference = reference
        op.matched_entity_type = "journal_entry"
        op.matched_entity_id = entry.id
        op.posted_at = datetime.now(UTC)
        posted.append(entry.id)

    for id, day, value, src_id, dst_id, suffix in _TRANSFERS:
        if src_id not in banks or dst_id not in banks:
            continue
        src_last4, dst_last4 = _BANKS[src_id][1], _BANKS[dst_id][1]
        # Incoming messages show the D360 receiving account, while the sender
        # account is identified by the statement.
        record(
            id, day, value, dst_last4, f"account-transfer:imported:{id}",
            f"D360 statement · {src_last4} to {dst_last4} · ref {suffix}",
            "Transfer", cash, cash, src=banks[src_id], dst=banks[dst_id],
        )
    for id, day, value, bank_id, code, marker, suffix, label in _EXPENSES:
        if bank_id not in banks:
            continue
        record(
            id, day, value, marker, f"bank-expense:{bank_id}:d360-statement:{id}",
            f"D360 {_BANKS[bank_id][1]} · {label} · statement ref {suffix}",
            "Expense", resolver.get_by_code(code), cash, src=banks[bank_id],
        )
    id, day, value, suffix = _RECEIPT
    record(
        id, day, value, "FAISAL ALJU", f"bank-income:4:d360-statement:{id}",
        f"D360 6042 · incoming transfer from external account · statement ref {suffix}",
        "Income", cash, resolver.get_by_code(4900), dst=lock,
    )

    if posted:
        db.commit()
    return posted
