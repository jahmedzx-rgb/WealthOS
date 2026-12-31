from datetime import UTC, date, datetime
from hashlib import sha256
import math
import re

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, func, not_, or_
from sqlalchemy.orm import Session, joinedload, selectinload

from app.database.engine import get_db
from app.document_imports.models import ImportBatch, ImportedOperation
from app.document_imports.posted_reconciliation import PostedQueueMatchRequest, reconcile_posted_queue
from app.document_imports.classification_feedback import operation_feedback_key
from app.document_imports.expense_feedback import (
    HOUSE_MAID_CATEGORY,
    described_d360_transfer_key,
    learned_house_maid_transfers,
)
from app.document_imports.schemas import ImportBatchInput, ImportedOperationConfirmation, ImportedOperationTypeUpdate
from app.document_imports.snb_capital_orders import reconcile_snb_capital_orders, source_execution
from app.api.v1.account import current_user
from app.core.models.user import User
from app.mobile_bridge.parser import amount_from_evidence, currency_from, normalize
from app.mobile_bridge.models import MobileMessage

router = APIRouter(prefix="/imports", tags=["Document imports"])


def public_operation_reference(operation_id: int) -> str:
    """Return a permanent human-readable reference for an imported operation."""
    return f"OP-{operation_id:09d}"


def pending_operation_sort_key(operation: ImportedOperation) -> tuple[float, int]:
    """Sort mixed legacy and phone dates by their actual instant, not raw text."""
    raw = (operation.transaction_date or "").strip()
    parsed: datetime | None = None
    if raw:
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            for pattern in (
                "%d/%m/%Y %H:%M",
                "%d-%m-%Y %H:%M",
                "%d/%m/%y %H:%M",
                "%d-%m-%y %H:%M",
                "%d/%m/%Y",
                "%d-%m-%Y",
                "%d/%m/%y",
                "%d-%m-%y",
            ):
                try:
                    parsed = datetime.strptime(raw, pattern)
                    break
                except ValueError:
                    continue
    if parsed is None:
        timestamp = float("-inf")
    else:
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        else:
            parsed = parsed.astimezone(UTC)
        timestamp = parsed.timestamp()
    return timestamp, operation.id or 0


def operation_identity(item) -> tuple:
    day, source = import_source_identity(item)
    return (item.operation_type.lower(), day, source)


def import_source_identity(item) -> tuple[str, str]:
    source = re.sub(r"\s+", " ", item.source_text.strip().lower())
    cells = [cell.strip() for cell in source.split("|")]
    if cells and re.fullmatch(r"\d+", cells[0]):
        cells = cells[1:]
    if len(cells) > 1 and re.fullmatch(
        r"(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{2,4})(?:[t ]\d{1,2}:\d{2}(?::\d{2})?)?",
        cells[0],
    ):
        cells = cells[1:]
    while cells and not cells[-1]:
        cells.pop()
    if cells and re.fullmatch(r"[-+]?\d[\d,]*(?:\.\d+)?", cells[-1]):
        cells.pop()  # A statement's running balance is not part of the transaction identity.
    transaction_date = item.transaction_date or ""
    day_match = re.match(r"(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2,4})", transaction_date)
    day = day_match.group(1) if day_match else transaction_date
    return day, "|".join(cells)


def reminder_is_due(value: datetime) -> bool:
    comparable = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return comparable <= datetime.now(UTC)


def amount_is_missing(value) -> bool:
    if value is None:
        return True
    try:
        return not math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return True


def repair_missing_batch_amounts(batches: list[ImportBatch]) -> int:
    """Repair missing/non-finite amounts before returning the review queue."""
    repaired = 0
    for batch in batches:
        for item in batch.operations:
            if not amount_is_missing(item.amount):
                continue
            evidence = (item.source_text or "").split(" | ", 3)
            body = evidence[3] if len(evidence) == 4 else item.description or item.source_text
            normalized_body = normalize(body)
            detected = amount_from_evidence(item.source_text, item.description)
            if detected is None:
                continue
            item.amount = detected
            if item.currency is None:
                item.currency = currency_from(normalized_body)
            repaired += 1
    return repaired


def repair_known_message_evidence(batches: list[ImportBatch], db: Session) -> int:
    """Restore exact phone wording for evidence that was manually mistyped."""
    wrong = "حوالة صادرة داخلية بمبلغ SAR 44"
    correct = "حوالة صادرة داخلية بـ SAR 44"
    repaired = 0
    for batch in batches:
        for item in batch.operations:
            if wrong not in item.description and wrong not in item.source_text:
                continue
            item.description = item.description.replace(wrong, correct)
            item.source_text = item.source_text.replace(wrong, correct)
            message = db.query(MobileMessage).filter(MobileMessage.imported_operation_id == item.id).first()
            if message is not None and wrong in message.body:
                message.body = message.body.replace(wrong, correct)
                message.content_hash = sha256(
                    f"{message.sender.strip().casefold()}|{message.received_at.isoformat()}|{message.body.strip()}".encode("utf-8")
                ).hexdigest()
            repaired += 1
    return repaired


def serialized_amount(item: ImportedOperation) -> float | None:
    if amount_is_missing(item.amount):
        detected = amount_from_evidence(item.source_text, item.description)
        return float(detected) if detected is not None else None
    return float(item.amount)


def serialize_operation(item: ImportedOperation):
    return {"id": item.id, "operation_reference": public_operation_reference(item.id), "operation_type": item.operation_type, "manual_operation_type": item.manual_operation_type, "description": item.description, "amount": serialized_amount(item), "currency": item.currency, "transaction_date": item.transaction_date, "card_last4": item.card_last4, "confidence": item.confidence, "source_text": item.source_text, "status": item.status, "matched_entity_type": item.matched_entity_type, "matched_entity_id": item.matched_entity_id, "posting_reference": item.posting_reference, "posted_at": item.posted_at}


def serialize_batch(batch: ImportBatch, operations=None):
    selected_operations = batch.operations if operations is None else operations
    return {"id": batch.id, "filename": batch.filename, "file_size": batch.file_size, "file_type": batch.file_type, "status": batch.status, "created_at": batch.created_at, "next_reminder_at": batch.next_reminder_at, "reminder_due": reminder_is_due(batch.next_reminder_at), "operations": [serialize_operation(item) for item in selected_operations]}


def save_batch(request: ImportBatchInput, db: Session = Depends(get_db), user: User = Depends(current_user)):
    order_keys = {fill.key for item in request.operations if (fill := source_execution(item)) is not None}
    if order_keys:
        # Serialize order updates for this owner across phone syncs and backfills.
        db.query(User.id).filter(User.id == user.id).with_for_update().one()
    confirmed = (db.query(ImportedOperation).join(ImportBatch).filter(ImportBatch.user_id == user.id, ImportedOperation.status == "CONFIRMED").all())
    confirmed_by_identity = {operation_identity(item): item for item in confirmed}
    user_batches = db.query(ImportBatch).filter(ImportBatch.user_id == user.id).all()
    user_batch_by_id = {item.id: item for item in user_batches}
    pending = (db.query(ImportedOperation).join(ImportBatch).filter(ImportBatch.user_id == user.id, ImportBatch.status != "REMOVED", ImportedOperation.status == "PENDING").order_by(ImportedOperation.id).all())
    pending_by_source = {}
    for prior in pending:
        prior_batch = user_batch_by_id.get(prior.batch_id)
        if prior_batch is None or not prior_batch.filename.lower().endswith(".xml"):
            continue
        pending_by_source.setdefault(import_source_identity(prior), []).append(prior)
    refreshed_or_new = []
    new_operations = []
    refreshed_batch_ids = set()
    batch = ImportBatch(user_id=user.id, filename=request.filename, file_size=request.file_size, file_type=request.file_type)
    db.add(batch)
    db.flush()
    for item in request.operations:
        values = item.model_dump()
        prior = confirmed_by_identity.get(operation_identity(item))
        if prior is not None:
            values.update(status="DUPLICATE", posting_reference=prior.posting_reference, matched_entity_type=prior.matched_entity_type, matched_entity_id=prior.matched_entity_id, posted_at=prior.posted_at)
            operation = ImportedOperation(**values)
            operation.batch_id = batch.id
            new_operations.append(operation)
        elif item.status == "PENDING" and pending_by_source.get(import_source_identity(item)):
            operation = pending_by_source[import_source_identity(item)].pop(0)
            for field in ("operation_type", "classification_key", "description", "amount", "currency", "transaction_date", "card_last4", "confidence", "source_text"):
                if operation.manual_operation_type is not None and field == "operation_type":
                    continue
                setattr(operation, field, values[field])
            prior_batch = user_batch_by_id.get(operation.batch_id)
            operation.batch_id = batch.id
            if prior_batch is not None and prior_batch.status != "REMOVED":
                refreshed_batch_ids.add(prior_batch.id)
        else:
            operation = ImportedOperation(**values)
            operation.batch_id = batch.id
            new_operations.append(operation)
        refreshed_or_new.append(operation)

    for operation in new_operations:
        db.add(operation)
    db.flush()
    if order_keys:
        awaiting = (db.query(ImportedOperation).join(ImportBatch)
                    .filter(ImportBatch.user_id == user.id, ImportBatch.status != "REMOVED",
                            ImportedOperation.status == "AWAITING_FINAL").all())
        operations_by_id = {item.id: item for item in [*confirmed, *pending, *awaiting, *refreshed_or_new]}
        refreshed_batch_ids.update(reconcile_snb_capital_orders(operations_by_id.values(), order_keys))
        db.flush()
    for prior_batch_id in refreshed_batch_ids:
        pending_count = db.query(ImportedOperation).filter(
            ImportedOperation.batch_id == prior_batch_id,
            ImportedOperation.status == "PENDING",
        ).count()
        if pending_count == 0:
            prior_batch = user_batch_by_id.get(prior_batch_id)
            if prior_batch is not None:
                prior_batch.status = "COMPLETED"
    if not any(operation.status == "PENDING" for operation in refreshed_or_new):
        batch.status = "COMPLETED"
    db.commit()
    db.refresh(batch)
    return serialize_batch(batch, refreshed_or_new)


@router.post("/batches", status_code=410)
def reject_file_imports(_user: User = Depends(current_user)):
    """File uploads are retired; the private SMS bridge calls save_batch internally."""
    raise HTTPException(status_code=410, detail="File importing is disabled. Operations are captured from the connected phone.")


@router.get("/batches/pending")
def pending_batches(db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Return pending batches after numeric-nan-repair-v5."""
    batches = db.query(ImportBatch).options(selectinload(ImportBatch.operations)).filter(ImportBatch.user_id == user.id, ImportBatch.status == "PENDING_REVIEW").order_by(ImportBatch.created_at.desc()).all()
    repairs = repair_missing_batch_amounts(batches) + repair_known_message_evidence(batches, db)
    if repairs:
        db.commit()
    return [serialize_batch(batch) for batch in batches]


@router.get("/operations/pending-page")
def pending_operations_page(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=10, le=100),
    operation_type: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    amount_min: float | None = None,
    amount_max: float | None = None,
    amount_state: str | None = None,
    verification: str | None = None,
    message: str | None = None,
    reference: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    """Return one lightweight review page with current ownership classification."""
    # Import lazily to avoid the mobile bridge/document import module cycle.
    # Classification is deliberately enforced by the read endpoint so old
    # drafts cannot remain stale when a browser-side refresh request fails.
    from app.api.v1.mobile_bridge import reclassify_pending_outgoing_transfers

    reclassify_pending_outgoing_transfers(
        db=db,
        user=user,
        since=date(2026, 11, 1),
        limit=5000,
    )
    pending = (
        db.query(ImportedOperation)
        .join(ImportBatch)
        .filter(
            ImportBatch.user_id == user.id,
            ImportBatch.status == "PENDING_REVIEW",
            ImportedOperation.status == "PENDING",
        )
    )
    if operation_type:
        pending = pending.filter(ImportedOperation.operation_type == operation_type)
    if date_from:
        pending = pending.filter(ImportedOperation.transaction_date >= date_from.isoformat())
    if date_to:
        # Dates are stored as ISO strings, so this includes the whole selected day.
        pending = pending.filter(ImportedOperation.transaction_date < f"{date_to.isoformat()}\uffff")
    if amount_min is not None:
        pending = pending.filter(ImportedOperation.amount >= amount_min)
    if amount_max is not None:
        pending = pending.filter(ImportedOperation.amount <= amount_max)
    if amount_state == "present":
        pending = pending.filter(ImportedOperation.amount.is_not(None))
    elif amount_state == "missing":
        pending = pending.filter(ImportedOperation.amount.is_(None))
    complete_evidence = and_(
        ImportedOperation.amount.is_not(None),
        ImportedOperation.amount > 0,
        func.trim(func.coalesce(ImportedOperation.currency, "")) != "",
        func.trim(func.coalesce(ImportedOperation.transaction_date, "")) != "",
        ImportedOperation.operation_type != "Unclassified",
    )
    if verification == "complete":
        pending = pending.filter(complete_evidence)
    elif verification == "review":
        pending = pending.filter(not_(complete_evidence))
    if message and message.strip():
        pending = pending.filter(ImportedOperation.description.ilike(f"%{message.strip()}%"))
    if reference and reference.strip():
        reference_digits = re.sub(r"\D", "", reference)
        if reference_digits:
            pending = pending.filter(ImportedOperation.id == int(reference_digits))
        else:
            pending = pending.filter(ImportedOperation.id < 0)
    total = pending.count()
    pages = max(1, math.ceil(total / page_size))
    current_page = min(page, pages)
    ordered_references = pending.with_entities(
        ImportedOperation.id,
        ImportedOperation.transaction_date,
    ).all()
    ordered_references.sort(key=pending_operation_sort_key, reverse=True)
    page_start = (current_page - 1) * page_size
    page_ids = [item.id for item in ordered_references[page_start:page_start + page_size]]
    page_items = (
        db.query(ImportedOperation)
        .options(joinedload(ImportedOperation.batch))
        .filter(ImportedOperation.id.in_(page_ids))
        .all()
    ) if page_ids else []
    items_by_id = {item.id: item for item in page_items}
    items = [items_by_id[item_id] for item_id in page_ids]
    batches = (
        db.query(ImportBatch)
        .filter(ImportBatch.user_id == user.id, ImportBatch.status == "PENDING_REVIEW")
        .order_by(ImportBatch.created_at.desc())
        .all()
    )
    pending_counts = dict(
        db.query(ImportedOperation.batch_id, func.count(ImportedOperation.id))
        .join(ImportBatch)
        .filter(
            ImportBatch.user_id == user.id,
            ImportBatch.status == "PENDING_REVIEW",
            ImportedOperation.status == "PENDING",
        )
        .group_by(ImportedOperation.batch_id)
        .all()
    )
    fields_detected = pending.filter(complete_evidence).count()
    house_maid_keys = learned_house_maid_transfers(db, user.id) if items else set()
    return {
        "items": [
            {
                **serialize_operation(item),
                "filename": item.batch.filename,
                "batch_id": item.batch_id,
                "expense_category": HOUSE_MAID_CATEGORY
                if item.operation_type == "Expense"
                and described_d360_transfer_key(item.description or "") in house_maid_keys
                else None,
            }
            for item in items
        ],
        "batches": [
            {"id": batch.id, "filename": batch.filename, "pending_count": pending_counts.get(batch.id, 0)}
            for batch in batches
            if pending_counts.get(batch.id, 0) > 0
        ],
        "page": current_page,
        "page_size": page_size,
        "pages": pages,
        "total": total,
        "fields_detected": fields_detected,
        "reminders_due": sum(1 for batch in batches if reminder_is_due(batch.next_reminder_at)),
    }


@router.post("/operations/reconcile-posted")
def reconcile_posted_operations(request: PostedQueueMatchRequest, db: Session = Depends(get_db),
                                user: User = Depends(current_user)):
    try:
        return reconcile_posted_queue(db, user.id, request)
    except ValueError as error:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.get("/batches")
def all_batches(db: Session = Depends(get_db), user: User = Depends(current_user)):
    batches = db.query(ImportBatch).options(selectinload(ImportBatch.operations)).filter(ImportBatch.user_id == user.id, ImportBatch.status != "REMOVED").order_by(ImportBatch.created_at.desc()).all()
    repairs = repair_missing_batch_amounts(batches) + repair_known_message_evidence(batches, db)
    if repairs:
        db.commit()
    return [serialize_batch(batch) for batch in batches]


@router.delete("/batches/{batch_id}", status_code=204)
def delete_batch(batch_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    batch = db.query(ImportBatch).options(selectinload(ImportBatch.operations)).filter(ImportBatch.id == batch_id, ImportBatch.user_id == user.id).first()
    if batch is None:
        raise HTTPException(status_code=404, detail="Imported document not found.")
    confirmed = [item for item in batch.operations if item.status == "CONFIRMED" or item.posting_reference]
    if confirmed:
        for item in list(batch.operations):
            if item not in confirmed:
                db.delete(item)
        batch.status = "REMOVED"
    else:
        db.delete(batch)
    db.commit()


@router.patch("/operations/{operation_id}/type")
def update_operation_type(
    operation_id: int,
    request: ImportedOperationTypeUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    operation = (db.query(ImportedOperation).join(ImportBatch).filter(
        ImportedOperation.id == operation_id,
        ImportBatch.user_id == user.id,
        ImportedOperation.status == "PENDING",
    ).first())
    if operation is None:
        raise HTTPException(status_code=404, detail="Pending imported operation not found.")
    operation.operation_type = request.operation_type
    operation.manual_operation_type = request.operation_type
    operation.classification_key = operation.classification_key or operation_feedback_key(operation)
    db.commit()
    db.refresh(operation)
    return serialize_operation(operation)


@router.patch("/operations/{operation_id}/{status}")
def update_operation(operation_id: int, status: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    if status not in {"PENDING", "IGNORED"}:
        raise HTTPException(status_code=400, detail="Unsupported review status.")
    operation = (db.query(ImportedOperation).join(ImportBatch).filter(ImportedOperation.id == operation_id, ImportBatch.user_id == user.id).first())
    if operation is None:
        raise HTTPException(status_code=404, detail="Imported operation not found.")
    operation.status = status
    db.flush()
    pending_count = db.query(ImportedOperation).filter(ImportedOperation.batch_id == operation.batch_id, ImportedOperation.status == "PENDING").count()
    if pending_count == 0:
        batch = db.get(ImportBatch, operation.batch_id)
        if batch is not None:
            batch.status = "COMPLETED"
    db.commit()
    return {"id": operation.id, "status": operation.status}


@router.post("/operations/{operation_id}/confirm")
def confirm_operation(operation_id: int, request: ImportedOperationConfirmation, db: Session = Depends(get_db), user: User = Depends(current_user)):
    operation = (db.query(ImportedOperation).join(ImportBatch).filter(ImportedOperation.id == operation_id, ImportBatch.user_id == user.id).first())
    if operation is None:
        raise HTTPException(status_code=404, detail="Imported operation not found.")
    if operation.status == "CONFIRMED":
        if operation.posting_reference == request.posting_reference:
            return {"id": operation.id, "status": operation.status, "posting_reference": operation.posting_reference}
        raise HTTPException(status_code=409, detail="This imported operation is already linked to another posted operation.")
    if operation.status in {"AWAITING_FINAL", "DUPLICATE"} and source_execution(operation) is not None:
        raise HTTPException(status_code=409, detail="Only the final execution notice can be confirmed.")
    operation.status = "CONFIRMED"
    operation.posting_reference = request.posting_reference.strip()
    operation.matched_entity_type = request.matched_entity_type
    operation.matched_entity_id = request.matched_entity_id
    operation.posted_at = datetime.now(UTC)
    db.flush()
    pending_count = db.query(ImportedOperation).filter(ImportedOperation.batch_id == operation.batch_id, ImportedOperation.status == "PENDING").count()
    if pending_count == 0:
        batch = db.get(ImportBatch, operation.batch_id)
        if batch is not None:
            batch.status = "COMPLETED"
    db.commit()
    return {"id": operation.id, "status": operation.status, "posting_reference": operation.posting_reference}
