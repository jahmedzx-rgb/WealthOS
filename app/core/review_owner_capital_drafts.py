"""Reconcile the approved owner's existing Saudi brokerage drafts without posting."""

from collections import Counter

from sqlalchemy import and_, or_

from app.core.approved_bank_queue_reconciliation import _bank
from app.core.models.entity import Entity
from app.core.models.user import User
from app.document_imports.models import ImportBatch, ImportedOperation
from app.document_imports.snb_capital_orders import reconcile_snb_capital_orders, source_execution
from app.investing.models.broker import Broker
from app.investing.models.portfolio import Portfolio
from app.mobile_bridge.senders import sender_group


def review_owner_capital_drafts(db):
    anchor = _bank(db, 2, "SNB", "7304")
    if anchor is None:
        return {"owner_verified": False}
    owner_id = anchor.user_id
    confirmed_portfolio = (db.query(Portfolio.id).join(Entity, Entity.id == Portfolio.entity_id)
                           .join(Broker, Broker.id == Portfolio.broker_id)
                           .filter(Entity.user_id == owner_id, Portfolio.id == 10,
                                   Portfolio.portfolio_number.endswith("8145"), Broker.user_id == owner_id,
                                   Broker.name == "AlAhli Tadawul").first())
    if confirmed_portfolio is None:
        return {"owner_verified": False}
    db.query(User.id).filter(User.id == owner_id).with_for_update().one()

    records = (db.query(ImportedOperation).join(ImportBatch)
               .filter(ImportBatch.user_id == owner_id,
                       or_(and_(ImportedOperation.status == "CONFIRMED",
                                ImportedOperation.posting_reference.is_not(None)),
                           and_(ImportBatch.status != "REMOVED",
                                ImportedOperation.status.in_(("PENDING", "AWAITING_FINAL")),
                                ImportedOperation.posting_reference.is_(None),
                                ImportedOperation.posted_at.is_(None)))).all())
    drafts = {}
    non_execution = Counter()
    confirmed = []
    for row in records:
        if row.status == "CONFIRMED":
            if source_execution(row) is not None:
                confirmed.append(row)
            continue
        parts = row.source_text.split(" | ", 3)
        sender = parts[1] if len(parts) == 4 else row.description.partition(" \u00b7 ")[0]
        if sender_group(sender) != "snbcapital":
            continue
        fill = source_execution(row)
        if fill is None:
            non_execution[row.operation_type] += 1
        else:
            drafts[row.id] = (row, fill)

    keys = {fill.key for row, fill in drafts.values()}
    reconcile_snb_capital_orders([*confirmed, *(row for row, fill in drafts.values())], keys)
    db.flush()
    counts = Counter(row.status for row, fill in drafts.values())
    awaiting = sorted(row.id for row, fill in drafts.values() if row.status == "AWAITING_FINAL")
    needs_review = sorted(row.id for row, fill in drafts.values()
                          if row.status == "PENDING" and row.operation_type == "Unclassified")
    db.commit()
    return {
        "owner_verified": True,
        "orders_checked": len(keys),
        "finals_pending": counts["PENDING"],
        "duplicates_archived": counts["DUPLICATE"],
        "awaiting_final": awaiting,
        "requires_manual_review": needs_review,
        "other_broker_drafts": dict(non_execution),
    }
