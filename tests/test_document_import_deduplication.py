from datetime import date
from decimal import Decimal

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.database.model_registry  # noqa: F401
from app.api.v1.document_imports import delete_batch, pending_batches, pending_operations_page, reject_file_imports, save_batch, update_operation_type
from app.api.v1.mobile_bridge import reclassify_pending_outgoing_transfers
from app.core.models.user import User
from app.database.base import Base
from app.document_imports.models import ImportBatch, ImportedOperation
from app.document_imports.classification_feedback import classification_feedback_key, learned_operation_type
from app.document_imports.schemas import ImportBatchInput, ImportedOperationInput, ImportedOperationTypeUpdate


def make_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def operation(source_text: str, amount: str = "961.67"):
    return ImportedOperationInput(operation_type="Trade", description=source_text, amount=Decimal(amount), transaction_date="03/03/2026", confidence=90, source_text=source_text)


def test_manual_queue_type_is_preserved_and_teaches_matching_messages():
    db = make_db()
    user = User(email="classification-feedback@example.com", full_name="Classification Feedback")
    db.add(user); db.flush()
    body = "حوالة واردة بمبلغ SAR 500 إلى حساب **3774 بتاريخ 01/11/2026"
    batch = ImportBatch(user_id=user.id, filename="phone.sms.xml", file_size=10, file_type="application/xml")
    db.add(batch); db.flush()
    item = ImportedOperation(
        batch_id=batch.id, operation_type="Transfer", description=f"WADAIE · {body}",
        amount=Decimal("500"), currency="SAR", transaction_date="2026-11-01T19:20:00+03:00",
        confidence=90, source_text=f"2026-11-01T19:20:00+03:00 | WADAIE | BANK | {body}", status="PENDING",
    )
    db.add(item); db.commit()

    updated = update_operation_type(item.id, ImportedOperationTypeUpdate(operation_type="Income"), db, user)
    assert updated["operation_type"] == "Income"
    assert updated["manual_operation_type"] == "Income"

    reclassify_pending_outgoing_transfers(db=db, user=user, since=date(2026, 11, 1))
    persisted = db.get(ImportedOperation, item.id)
    assert persisted.operation_type == "Income"
    assert learned_operation_type(db, user.id, persisted.classification_key) == "Income"
    assert classification_feedback_key("WADAIE", body.replace("500", "725").replace("01/11/2026", "04/11/2026")) == persisted.classification_key


def test_conflicting_manual_feedback_does_not_force_an_ambiguous_type():
    db = make_db()
    user = User(email="ambiguous-feedback@example.com", full_name="Ambiguous Feedback")
    db.add(user); db.flush()
    body = "حوالة واردة بمبلغ SAR 500 إلى حساب **3774 بتاريخ 01/11/2026"
    key = classification_feedback_key("WADAIE", body)
    batch = ImportBatch(user_id=user.id, filename="phone.sms.xml", file_size=10, file_type="application/xml")
    db.add(batch); db.flush()
    db.add_all([
        ImportedOperation(batch_id=batch.id, operation_type="Income", manual_operation_type="Income", classification_key=key, description=f"WADAIE · {body}", amount=Decimal("500"), currency="SAR", confidence=90, source_text=body, status="PENDING"),
        ImportedOperation(batch_id=batch.id, operation_type="Transfer", manual_operation_type="Transfer", classification_key=key, description=f"WADAIE · {body}", amount=Decimal("500"), currency="SAR", confidence=90, source_text=body, status="PENDING"),
    ])
    db.commit()

    assert learned_operation_type(db, user.id, key) is None


def test_direct_file_import_endpoint_is_retired():
    with pytest.raises(HTTPException) as error:
        reject_file_imports()
    assert error.value.status_code == 410


def test_reimported_confirmed_operation_is_marked_duplicate():
    db = make_db()
    user = User(email="dedupe@example.com", full_name="Dedupe Test")
    db.add(user)
    db.commit()
    source = "2 | 03/03/2026 | شراء | السهم 4002 | 20260303013068 | 961.67 | | 39.16"
    first = save_batch(ImportBatchInput(filename="first.xls", file_size=10, operations=[operation(source)]), db, user)
    original = db.get(ImportedOperation, first["operations"][0]["id"])
    original.status = "CONFIRMED"
    original.posting_reference = "trade:42"
    db.commit()

    second = save_batch(ImportBatchInput(filename="renamed.xls", file_size=10, operations=[operation(source)]), db, user)

    assert second["status"] == "COMPLETED"
    assert second["operations"][0]["status"] == "DUPLICATE"
    assert second["operations"][0]["posting_reference"] == "trade:42"


def test_sms_reimport_refreshes_pending_operation_time_without_duplicate():
    db = make_db()
    user = User(email="sms-refresh@example.com", full_name="SMS Refresh Test")
    db.add(user)
    db.commit()
    old_source = "2026-09-25 | NEO | Purchase at Example Store for SAR 18.50"
    first = save_batch(
        ImportBatchInput(filename="sms-backup.xml", file_size=100, file_type="application/xml", operations=[
            ImportedOperationInput(operation_type="Expense", description=old_source, amount=Decimal("18.50"), transaction_date="2026-09-25", confidence=70, source_text=old_source),
        ]), db, user,
    )
    original_id = first["operations"][0]["id"]

    new_source = "2026-09-25T16:37 | NEO | Purchase at Example Store for SAR 18.50"
    refreshed = save_batch(
        ImportBatchInput(filename="sms-backup-new.xml", file_size=120, file_type="application/xml", operations=[
            ImportedOperationInput(operation_type="Expense", description=new_source, amount=Decimal("18.50"), transaction_date="2026-09-25T16:37", confidence=90, source_text=new_source),
        ]), db, user,
    )

    assert refreshed["operations"][0]["id"] == original_id
    assert refreshed["operations"][0]["transaction_date"] == "2026-09-25T16:37"
    assert refreshed["operations"][0]["source_text"] == new_source
    assert refreshed["filename"] == "sms-backup-new.xml"
    assert db.get(ImportedOperation, original_id).batch_id == refreshed["id"]
    assert db.query(ImportBatch).filter(ImportBatch.user_id == user.id).count() == 2
    assert db.get(ImportBatch, first["id"]).status == "COMPLETED"
    assert db.query(ImportedOperation).filter(ImportedOperation.status == "PENDING").count() == 1
    queue = pending_batches(db, user)
    assert [batch["id"] for batch in queue] == [refreshed["id"]]
    assert [item["id"] for item in queue[0]["operations"]] == [original_id]


def test_pending_operations_page_returns_only_requested_rows_and_totals():
    db = make_db()
    user = User(email="paged-review@example.com", full_name="Paged Review Test")
    db.add(user)
    db.commit()
    batch = ImportBatch(user_id=user.id, filename="phone.xml", file_size=100, file_type="application/xml")
    batch.operations = [
        ImportedOperation(
            operation_type="Expense",
            description=f"Message {index}",
            amount=Decimal(index),
                currency="SAR",
            transaction_date=f"2026-11-{index:02d}T10:00",
            confidence=90,
            source_text=f"Message {index}",
            status="PENDING",
        )
        for index in range(1, 13)
    ]
    db.add(batch)
    db.commit()

    result = pending_operations_page(page=2, page_size=10, db=db, user=user)

    assert result["total"] == 12
    assert result["pages"] == 2
    assert result["page"] == 2
    assert len(result["items"]) == 2
    assert result["items"][0]["description"] == "Message 2"
    assert result["fields_detected"] == 12
    assert result["batches"] == [{"id": batch.id, "filename": "phone.xml", "pending_count": 12}]


def test_pending_operations_page_filters_the_entire_queue_before_pagination():
    db = make_db()
    user = User(email="filtered-review@example.com", full_name="Filtered Review Test")
    db.add(user)
    db.commit()
    batch = ImportBatch(user_id=user.id, filename="phone.xml", file_size=100, file_type="application/xml")
    batch.operations = [
        ImportedOperation(operation_type="Income", description="External salary", amount=Decimal("500"), currency="SAR", transaction_date="2026-11-04T10:00", confidence=90, source_text="External salary", status="PENDING"),
        ImportedOperation(operation_type="Income", description="Unknown currency", amount=Decimal("500"), transaction_date="2026-11-04T10:00", confidence=90, source_text="Unknown currency", status="PENDING"),
        ImportedOperation(operation_type="Income", description="Older income", amount=Decimal("200"), transaction_date="2026-11-01T10:00", confidence=90, source_text="Older income", status="PENDING"),
        ImportedOperation(operation_type="Expense", description="Store purchase", amount=Decimal("25"), transaction_date="2026-11-04T11:00", confidence=90, source_text="Store purchase", status="PENDING"),
    ]
    db.add(batch)
    db.commit()

    result = pending_operations_page(
        page=1,
        page_size=10,
        operation_type="Income",
        date_from=date(2026, 11, 3),
        date_to=date(2026, 11, 4),
        amount_min=400,
        verification="complete",
        db=db,
        user=user,
    )

    assert result["total"] == 1
    assert [item["description"] for item in result["items"]] == ["External salary"]
    assert result["pages"] == 1


def test_pending_operations_page_sorts_mixed_date_formats_by_actual_time():
    db = make_db()
    user = User(email="mixed-date-review@example.com", full_name="Mixed Date Review Test")
    db.add(user)
    db.commit()
    batch = ImportBatch(user_id=user.id, filename="phone.xml", file_size=100, file_type="application/xml")
    batch.operations = [
        ImportedOperation(operation_type="Expense", description="Fuel", amount=Decimal("136.91"), transaction_date="2026-11-03T07:39:00+03:00", confidence=90, source_text="Fuel", status="PENDING"),
        ImportedOperation(operation_type="Card payment", description="Card payment", amount=Decimal("400"), transaction_date="03/11/2026 11:11", confidence=90, source_text="Card payment", status="PENDING"),
        ImportedOperation(operation_type="Income", description="Cashback", amount=Decimal("0.22"), transaction_date="2026-11-03T18:11:00+03:00", confidence=90, source_text="Cashback", status="PENDING"),
    ]
    db.add(batch)
    db.commit()

    result = pending_operations_page(page=1, page_size=10, db=db, user=user)

    assert [item["description"] for item in result["items"]] == ["Cashback", "Card payment", "Fuel"]


def test_reimport_refreshes_repeated_identical_sms_one_at_a_time():
    db = make_db()
    user = User(email="sms-repeat@example.com", full_name="SMS Repeat Test")
    db.add(user)
    db.commit()
    old_source = "2026-09-25 | NEO | Purchase at Example Store for SAR 18.50"
    first = save_batch(
        ImportBatchInput(filename="sms-backup.xml", file_size=100, file_type="application/xml", operations=[
            ImportedOperationInput(operation_type="Expense", description=old_source, amount=Decimal("18.50"), transaction_date="2026-09-25", confidence=70, source_text=old_source),
            ImportedOperationInput(operation_type="Expense", description=old_source, amount=Decimal("18.50"), transaction_date="2026-09-25", confidence=70, source_text=old_source),
        ]), db, user,
    )
    old_ids = [item["id"] for item in first["operations"]]
    new_sources = [
        "2026-09-25T16:37 | NEO | Purchase at Example Store for SAR 18.50",
        "2026-09-25T18:12 | NEO | Purchase at Example Store for SAR 18.50",
    ]
    refreshed = save_batch(
        ImportBatchInput(filename="sms-backup-new.xml", file_size=120, file_type="application/xml", operations=[
            ImportedOperationInput(operation_type="Expense", description=source, amount=Decimal("18.50"), transaction_date=source.split(" | ")[0], confidence=90, source_text=source)
            for source in new_sources
        ]), db, user,
    )

    assert {item["id"] for item in refreshed["operations"]} == set(old_ids)
    assert [item["transaction_date"] for item in refreshed["operations"]] == ["2026-09-25T16:37", "2026-09-25T18:12"]
    assert {db.get(ImportedOperation, item_id).batch_id for item_id in old_ids} == {refreshed["id"]}
    assert db.get(ImportBatch, first["id"]).status == "COMPLETED"
    assert db.query(ImportedOperation).filter(ImportedOperation.status == "PENDING").count() == 2


def test_reimport_after_deleting_old_sms_file_restores_operation_in_new_file():
    db = make_db()
    user = User(email="sms-delete-reimport@example.com", full_name="SMS Delete Reimport Test")
    db.add(user)
    db.commit()
    source = "2026-09-25 | NEO | Purchase at Example Store for SAR 18.50"
    first = save_batch(
        ImportBatchInput(filename="sms-backup.xml", file_size=100, file_type="application/xml", operations=[
            ImportedOperationInput(operation_type="Expense", description=source, amount=Decimal("18.50"), transaction_date="2026-09-25", confidence=70, source_text=source),
        ]), db, user,
    )

    delete_batch(first["id"], db, user)
    assert db.get(ImportBatch, first["id"]) is None

    refreshed_source = "2026-09-25T16:37 | NEO | Purchase at Example Store for SAR 18.50"
    reimported = save_batch(
        ImportBatchInput(filename="sms-backup-again.xml", file_size=120, file_type="application/xml", operations=[
            ImportedOperationInput(operation_type="Expense", description=refreshed_source, amount=Decimal("18.50"), transaction_date="2026-09-25T16:37", confidence=90, source_text=refreshed_source),
        ]), db, user,
    )

    assert reimported["filename"] == "sms-backup-again.xml"
    assert reimported["operations"][0]["status"] == "PENDING"
    assert reimported["operations"][0]["transaction_date"] == "2026-09-25T16:37"
    assert len(pending_batches(db, user)) == 1
    assert len(pending_batches(db, user)[0]["operations"]) == 1


def test_delete_hides_file_but_preserves_confirmed_audit_record():
    db = make_db()
    user = User(email="remove@example.com", full_name="Remove Test")
    db.add(user)
    db.commit()
    batch = ImportBatch(user_id=user.id, filename="statement.xls", file_size=10, file_type="application/vnd.ms-excel")
    batch.operations = [
        ImportedOperation(operation_type="Trade", description="posted", amount=Decimal("10"), confidence=90, source_text="posted", status="CONFIRMED", posting_reference="trade:1"),
        ImportedOperation(operation_type="Transfer", description="draft", amount=Decimal("20"), confidence=90, source_text="draft", status="PENDING"),
    ]
    db.add(batch)
    db.commit()
    batch_id = batch.id
    confirmed_id = batch.operations[0].id

    delete_batch(batch_id, db, user)

    assert db.get(ImportBatch, batch_id).status == "REMOVED"
    assert db.get(ImportedOperation, confirmed_id) is not None
    assert db.query(ImportedOperation).filter(ImportedOperation.batch_id == batch_id).count() == 1
