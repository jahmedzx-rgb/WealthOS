"""Count the active owner's review queue without modifying it."""

from collections import Counter
from datetime import UTC, date, datetime, timedelta, timezone

from sqlalchemy import text

from app.accounting.models import BankAccount
from app.document_imports.models import ImportBatch, ImportedOperation


_SAUDI = timezone(timedelta(hours=3))


def owner_review_queue_count(db):
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SET TRANSACTION READ ONLY"))
    owner = db.query(BankAccount.user_id).filter(
        BankAccount.id == 2, BankAccount.bank_name.ilike("SNB"),
        BankAccount.account_identifier.endswith("7304"), BankAccount.currency_code == "SAR",
    ).one_or_none()
    if owner is None:
        return {"status": "owner_unverified"}
    queue = (db.query(ImportedOperation.transaction_date)
             .join(ImportBatch)
             .filter(ImportBatch.user_id == owner.user_id, ImportBatch.status == "PENDING_REVIEW",
                     ImportedOperation.status == "PENDING").all())
    periods = Counter()
    for stamp, in queue:
        try:
            timestamp = datetime.fromisoformat(stamp or "")
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=UTC)
            day = timestamp.astimezone(_SAUDI).date()
        except ValueError:
            periods["undated"] += 1
            continue
        if date(2026, 1, 1) <= day <= date(2026, 11, 30):
            periods["jan_nov"] += 1
        elif day > date(2026, 11, 30):
            periods["after_nov"] += 1
        else:
            periods["older"] += 1
    awaiting = (db.query(ImportedOperation.id).join(ImportBatch)
                .filter(ImportBatch.user_id == owner.user_id, ImportBatch.status != "REMOVED",
                        ImportedOperation.status == "AWAITING_FINAL").count())
    return {"total": len(queue), **periods, "awaiting_final_outside_queue": awaiting}
