import hashlib
import re

from sqlalchemy.orm import Session

from app.document_imports.models import ImportBatch, ImportedOperation


def classification_feedback_key(sender: str, body: str) -> str:
    """Build a stable SMS-template key while retaining masked account suffixes."""
    clean_sender = re.sub(r"\s+", " ", (sender or "").strip().casefold())
    clean_body = re.sub(r"\s+", " ", (body or "").strip().casefold())
    suffixes = sorted(set(re.findall(r"(?:\*{1,4}|x{1,4})(\d{4})", clean_body)))
    template = re.sub(r"\d+(?:[.,٫]\d+)?", "#", clean_body)
    template = re.sub(r"#+(?:[/:\-.]+#+)+", "#", template)
    template = re.sub(r"\s+", " ", template).strip()
    payload = f"{clean_sender}|{template}|{','.join(suffixes)}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def operation_feedback_key(operation: ImportedOperation) -> str:
    description = (operation.description or "").split(" · ", 1)
    if len(description) == 2:
        return classification_feedback_key(description[0], description[1])
    evidence = (operation.source_text or "").split(" | ", 3)
    if len(evidence) == 4:
        return classification_feedback_key(evidence[1], evidence[3])
    return classification_feedback_key("", operation.description or operation.source_text or "")


def learned_operation_type(db: Session, user_id: int, key: str) -> str | None:
    labels = {
        value for (value,) in (
            db.query(ImportedOperation.manual_operation_type)
            .join(ImportBatch, ImportBatch.id == ImportedOperation.batch_id)
            .filter(
                ImportBatch.user_id == user_id,
                ImportedOperation.classification_key == key,
                ImportedOperation.manual_operation_type.is_not(None),
            )
            .all()
        )
        if value
    }
    # Conflicting human labels mean the SMS template is genuinely ambiguous.
    return next(iter(labels)) if len(labels) == 1 else None
