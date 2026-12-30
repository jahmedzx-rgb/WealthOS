from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from typing import Annotated
import hmac
import math
import re
import secrets
import uuid

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, Request
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.v1.account import current_user
from app.api.v1.document_imports import save_batch
from app.core.models.user import User
from app.database.engine import get_db
from app.document_imports.schemas import ImportBatchInput, ImportedOperationInput
from app.document_imports.models import ImportBatch, ImportedOperation
from app.document_imports.classification_feedback import classification_feedback_key, learned_operation_type
from app.document_imports.expense_feedback import (
    d360_outgoing_transfer_key,
    described_d360_transfer_key,
    learned_house_maid_transfers,
)
from app.accounting.models.bank_account import BankAccount
from app.accounting.models.journal_entry import JournalEntry
from app.accounting.schemas.journal import JournalLineInput
from app.accounting.services.account_resolver import AccountResolver
from app.core.models.entity import Entity
from app.investing.models.portfolio import Portfolio
from app.accounting.services.ledger_service import LedgerService
from app.investing.models.distribution_announcement import DistributionAnnouncement
from app.investing.models.portfolio import Portfolio
from app.investing.models.position import Position
from app.investing.models.security import Security
from app.investing.services.distribution_tracking_service import DistributionTrackingService
from app.mobile_bridge.models import MobileDevice, MobileMessage, MobilePairing
from app.mobile_bridge.parser import (
    amount_from_evidence,
    currency_from,
    is_sensitive_authentication_message,
    normalize,
    parse_financial_message,
)
from app.mobile_bridge.schemas import DeviceSenderUpdate, MobileMessageBatch, PairingClaim, PairingCreate
from app.mobile_bridge.senders import aliases_for, sender_is_allowed
from app.security.web_auth import check_rate_limit, client_key, token_digest


router = APIRouter(prefix="/mobile", tags=["Mobile bridge"])

OUTGOING_TRANSFER_PATTERN = re.compile(
    r"(?:حوالة|تحويل)\s+(?:(?:مالية|داخلية|محلية)\s+){0,2}صادرة|"
    r"outgoing(?:\s+\w+){0,3}\s+transfer|transfer\s+(?:sent|outgoing)",
    re.I,
)
INCOMING_TRANSFER_PATTERN = re.compile(
    r"(?:حوالة|تحويل)\s+(?:مالية\s+)?واردة|"
    r"incoming(?:\s+\w+){0,3}\s+transfer|transfer\s+(?:received|incoming)",
    re.I,
)
INCOMING_FUNDS_PATTERN = re.compile(
    r"(?:تم\s+)?(?:إيداع|ايداع)\s+(?:مبلغ\s+)?[^\n]{0,80}?(?:في|إلى|الى)\s+(?:حسابك|محفظتك)|"
    r"(?:تم\s+)?تحويل\s+(?:مبلغ\s+)?[^\n]{0,80}?(?:إلى|الى)\s+حسابك|"
    r"(?:استلام|استلمت)\s+(?:مبلغ\s+)?[^\n]{0,80}?(?:في\s+حسابك)?|"
    r"(?:amount|funds?)\s+(?:was|were|has\s+been)?\s*(?:credited|deposited|received)\s+(?:to|into|in)\s+(?:your\s+)?account|"
    r"(?:your\s+)?account\s+(?:was|has\s+been)?\s*(?:credited|funded)|"
    r"(?:payment|funds?)\s+received",
    re.I,
)
DESTINATION_ACCOUNT_PATTERNS = (
    re.compile(r"(?:إلى|الى|ل)\s*ـ*(?:حساب\s*)?[:：]?\s*[*xX•·\s]*([0-9]{4})\b", re.I),
    re.compile(r"\bto\s*:?\s*(?:account\s*)?[*xX•·\s]*([0-9]{4})\b", re.I),
)
SOURCE_ACCOUNT_PATTERNS = (
    re.compile(r"(?:من|from)\s*:?\s*(?:حساب\s*)?[*xX•·\s]*([0-9]{4})\b", re.I),
    re.compile(r"(?:المصدر|حساب\s+المصدر|source(?:\s+account)?)\s*:?\s*(?:حساب\s*)?[*xX•·\s]*([0-9]{4})\b", re.I),
    re.compile(
        r"(?:من|from)\s*:?\s*(?:الحساب|account)?\s*(?:المنتهي\s*(?:بـ|ب)?|ending\s+(?:in|with))?"
        r"\s*[*xX•·\s]*([0-9]{4})\b",
        re.I,
    ),
    re.compile(r"\bfrom\s*:?.{0,80}?\biban\s*:?\s*[*xX•·\s]*([0-9]{4})\b", re.I),
    re.compile(
        r"(?:\bsender\b|مرسل|من)\s*:?.{0,120}?(?:\biban\b|آيبان|ايبان)\s*:?\s*[*xX•·\s]*([0-9]{4})\b",
        re.I,
    ),
)
OWNED_ASSET_TRANSFER_PATTERN = re.compile(
    r"\b(?:wadaie|abyan|stake|afaq|alkhabeer|dinar|snb[ -]?capital|alinma[ -]?capital|alrajhi[ -]?capital)\b|"
    r"ودائع|أبيان|ابيان|آفاق|افاق|الخبير|دينار|الأهلي كابيتال|الإنماء للاستثمار|الراجحي المالية",
    re.I,
)
def _account_last4(value: str | None) -> str | None:
    digits = re.sub(r"\D", "", normalize(value or ""))
    return digits[-4:] if len(digits) >= 4 else None


def _owned_account_suffixes(db: Session, user_id: int) -> set[str]:
    """Return bank-account suffixes only.

    Portfolio identifiers and correction-history values are intentionally
    excluded: matching a third party's account by the same last four digits
    would create a false internal transfer. The current bank-account register
    is the ownership source of truth; investment-platform transfers are
    recognized by their institution names instead.
    """
    suffixes = {
        suffix
        for (value,) in db.query(BankAccount.account_identifier).filter(BankAccount.user_id == user_id).all()
        if (suffix := _account_last4(value)) is not None
    }
    return suffixes


def _destination_account_suffix(body: str) -> str | None:
    text = normalize(body)
    for pattern in DESTINATION_ACCOUNT_PATTERNS:
        if match := pattern.search(text):
            return match.group(1)
    return None


def _source_account_suffix(body: str) -> str | None:
    text = normalize(body)
    for pattern in SOURCE_ACCOUNT_PATTERNS:
        if match := pattern.search(text):
            return match.group(1)
    return None


def _owner_aware_operation_type(
    operation_type: str,
    body: str,
    owned_account_suffixes: set[str],
) -> str:
    """Classify transfers using the user's durable account identifiers.

    Outbound transfers to third parties are expenses and inbound transfers
    from third parties are income. Transfers between the user's own accounts
    remain internal. For inbound transfers, a missing source identifier is
    treated as external income: banks often include only the sender name, and
    the user's own accounts are still protected by institution markers and
    any durable source suffix that is present.
    """
    text = normalize(body)
    if operation_type not in {"Transfer", "Income"}:
        return operation_type
    if operation_type == "Transfer" and OUTGOING_TRANSFER_PATTERN.search(text) is not None:
        if OWNED_ASSET_TRANSFER_PATTERN.search(text) is not None:
            return operation_type
        destination = _destination_account_suffix(text)
        if destination is None:
            return operation_type
        return "Transfer" if destination in owned_account_suffixes else "Expense"
    # Do not depend on a bank's wording for inbound funds. If a message that
    # represents income/transfer exposes a source account, ownership alone is
    # authoritative even when the bank changes "deposit", "credit", or
    # "received" phrasing.
    if operation_type == "Transfer" and OWNED_ASSET_TRANSFER_PATTERN.search(text) is not None:
        return "Transfer"
    source = _source_account_suffix(text)
    if source is not None:
        return "Transfer" if source in owned_account_suffixes else "Income"
    is_incoming = (
        INCOMING_TRANSFER_PATTERN.search(text) is not None
        or INCOMING_FUNDS_PATTERN.search(text) is not None
    )
    if is_incoming:
        if OWNED_ASSET_TRANSFER_PATTERN.search(text) is not None and operation_type == "Transfer":
            return "Transfer"
        # Account ownership is authoritative; the counterparty's name is not.
        # An inbound message is an internal transfer only when its source
        # account is one of the user's registered accounts.
        return "Income"
    return operation_type


def _feedback_aware_operation_type(
    db: Session,
    user_id: int,
    sender: str,
    body: str,
    parsed_type: str,
    owned_account_suffixes: set[str],
) -> tuple[str, str]:
    key = classification_feedback_key(sender, body)
    payment_key = d360_outgoing_transfer_key(sender, body)
    if payment_key is not None and payment_key in learned_house_maid_transfers(db, user_id):
        return "Expense", key
    learned = learned_operation_type(db, user_id, key)
    return learned or _owner_aware_operation_type(parsed_type, body, owned_account_suffixes), key

# Trusted financial senders that must remain available for the private bridge
# even when an older paired device still has a cached allowlist.
BUILT_IN_FINANCIAL_SENDERS = {
    "Abyan Trade",
    "ABYAN",
    "AfaqCapital",
    "EJAR",
    "Alkhabeer",
    "SNB-Capital",
    "alinmaCPTL",
    "ALRajhiCPTL",
    "Jazira Bank",
    "BankAlbilad",
    "RiyadBank",
    "STC Bank",
    "Vision Bank",
}


def _effective_sender_allowlist(device: MobileDevice) -> list[str]:
    configured = {sender.strip() for sender in (device.sender_allowlist or []) if sender.strip()}
    if not configured:
        return []
    expanded = {
        alias
        for sender in configured | BUILT_IN_FINANCIAL_SENDERS
        for alias in aliases_for(sender)
    }
    return sorted(expanded, key=str.casefold)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _serialize_device(device: MobileDevice) -> dict:
    return {
        "id": device.id,
        "public_id": device.public_id,
        "device_name": device.device_name,
        "platform": device.platform,
        "status": device.status,
        "sender_allowlist": device.sender_allowlist or [],
        "app_version": device.app_version,
        "os_version": device.os_version,
        "created_at": device.created_at,
        "activated_at": device.activated_at,
        "last_seen_at": device.last_seen_at,
        "last_sync_at": device.last_sync_at,
        "revoked_at": device.revoked_at,
    }


def current_mobile_device(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> MobileDevice:
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.casefold() != "bearer" or not token:
        raise HTTPException(status_code=401, detail={"key": "mobile.token_required"})
    device = db.query(MobileDevice).filter(
        MobileDevice.token_hash == token_digest(token),
        MobileDevice.status == "ACTIVE",
    ).first()
    if device is None:
        raise HTTPException(status_code=401, detail={"key": "mobile.token_invalid"})
    return device


@router.post("/pairings")
def create_pairing(
    payload: PairingCreate,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    now = datetime.now(UTC)
    db.query(MobilePairing).filter(
        MobilePairing.user_id == user.id,
        MobilePairing.used_at.is_(None),
    ).delete(synchronize_session=False)
    public_id = str(uuid.uuid4())
    secret = secrets.token_urlsafe(32)
    pairing_secret = f"{public_id}.{secret}"
    pairing = MobilePairing(
        public_id=public_id,
        user_id=user.id,
        secret_hash=token_digest(pairing_secret),
        sender_allowlist=payload.sender_allowlist,
        expires_at=now + timedelta(minutes=10),
    )
    db.add(pairing)
    db.commit()
    return {
        "pairing_id": public_id,
        "pairing_secret": pairing_secret,
        "expires_at": pairing.expires_at,
        "sender_allowlist": payload.sender_allowlist,
    }


@router.post("/pairings/claim")
def claim_pairing(payload: PairingClaim, request: Request, db: Session = Depends(get_db)):
    check_rate_limit(db, client_key(request, "mobile-pairing"), 20, 900)
    public_id = payload.pairing_secret.split(".", 1)[0]
    pairing = db.query(MobilePairing).filter(MobilePairing.public_id == public_id).with_for_update().first()
    now = datetime.now(UTC)
    valid = bool(
        pairing
        and pairing.used_at is None
        and _aware(pairing.expires_at) > now
        and hmac.compare_digest(pairing.secret_hash, token_digest(payload.pairing_secret))
    )
    if not valid or pairing is None:
        raise HTTPException(status_code=401, detail={"key": "mobile.pairing_invalid"})
    raw_token = f"wos_{secrets.token_urlsafe(40)}"
    device = db.query(MobileDevice).filter(
        MobileDevice.user_id == pairing.user_id,
        MobileDevice.installation_id == payload.installation_id,
    ).with_for_update().first()
    if device is None:
        device = MobileDevice(
            public_id=str(uuid.uuid4()),
            user_id=pairing.user_id,
            device_name=payload.device_name,
            installation_id=payload.installation_id,
            token_hash=token_digest(raw_token),
            sender_allowlist=pairing.sender_allowlist or [],
        )
        db.add(device)
    else:
        device.device_name = payload.device_name
        device.token_hash = token_digest(raw_token)
        device.status = "ACTIVE"
        device.revoked_at = None
        device.activated_at = now
    device.app_version = payload.app_version
    device.os_version = payload.os_version
    device.sender_allowlist = pairing.sender_allowlist or device.sender_allowlist or []
    pairing.used_at = now
    db.commit()
    db.refresh(device)
    return {
        "device_id": device.public_id,
        "device_token": raw_token,
        "sender_allowlist": device.sender_allowlist or [],
    }


@router.get("/devices")
def list_devices(db: Session = Depends(get_db), user: User = Depends(current_user)):
    devices = db.query(MobileDevice).filter(MobileDevice.user_id == user.id).order_by(MobileDevice.created_at.desc()).all()
    return [_serialize_device(device) for device in devices]


@router.patch("/devices/{device_id}/senders")
def update_device_senders(
    device_id: int,
    payload: DeviceSenderUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    device = db.query(MobileDevice).filter(MobileDevice.id == device_id, MobileDevice.user_id == user.id).first()
    if device is None:
        raise HTTPException(status_code=404, detail={"key": "mobile.device_not_found"})
    device.sender_allowlist = payload.sender_allowlist
    db.commit()
    return _serialize_device(device)


@router.delete("/devices/{device_id}")
def revoke_device(device_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    device = db.query(MobileDevice).filter(MobileDevice.id == device_id, MobileDevice.user_id == user.id).first()
    if device is None:
        raise HTTPException(status_code=404, detail={"key": "mobile.device_not_found"})
    device.status = "REVOKED"
    device.revoked_at = datetime.now(UTC)
    device.token_hash = token_digest(f"revoked_{secrets.token_urlsafe(32)}")
    db.commit()
    return {"id": device.id, "status": device.status}


@router.get("/device/config")
def device_config(device: MobileDevice = Depends(current_mobile_device)):
    return {
        "device_id": device.public_id,
        "sender_allowlist": _effective_sender_allowlist(device),
        "max_batch_size": 500,
        "review_before_posting": True,
    }


@router.get("/messages")
def list_mobile_messages(
    sender: str | None = None,
    imported: bool | None = None,
    limit: int = Query(default=500, ge=1, le=5000),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    query = db.query(MobileMessage).filter(MobileMessage.user_id == user.id)
    if sender:
        query = query.filter(MobileMessage.sender.ilike(f"%{sender.strip()}%"))
    if imported is True:
        query = query.filter(MobileMessage.imported_operation_id.is_not(None))
    elif imported is False:
        query = query.filter(MobileMessage.imported_operation_id.is_(None))
    rows = query.order_by(MobileMessage.received_at.desc()).limit(limit).all()
    return [{
        "id": item.id,
        "sender": item.sender,
        "body": item.body,
        "received_at": item.received_at,
        "imported_operation_id": item.imported_operation_id,
        "captured_at": item.created_at,
    } for item in rows]


@router.delete("/messages/sensitive-authentication")
def purge_sensitive_authentication_messages(
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    """Permanently remove OTP/passcode evidence that predates the ingestion guard."""
    messages = db.query(MobileMessage).filter(MobileMessage.user_id == user.id).all()
    sensitive_messages = [item for item in messages if is_sensitive_authentication_message(item.body)]
    linked_operation_ids = {
        item.imported_operation_id for item in sensitive_messages if item.imported_operation_id is not None
    }
    operations = (db.query(ImportedOperation)
        .join(ImportBatch, ImportBatch.id == ImportedOperation.batch_id)
        .filter(
            ImportBatch.user_id == user.id,
            ImportedOperation.status == "PENDING",
            ImportedOperation.posting_reference.is_(None),
        )
        .all())
    sensitive_operations = []
    for operation in operations:
        evidence = " ".join(filter(None, (operation.description, operation.source_text)))
        if operation.id in linked_operation_ids or is_sensitive_authentication_message(evidence):
            sensitive_operations.append(operation)
    for item in sensitive_messages:
        db.delete(item)
    for operation in sensitive_operations:
        db.delete(operation)
    db.commit()
    return {
        "deleted_messages": len(sensitive_messages),
        "deleted_pending_operations": len(sensitive_operations),
        "confirmed_entries_untouched": True,
    }


def reparse_unlinked_mobile_messages(
    *,
    db: Session,
    user: User,
    since: date = date(2026, 11, 1),
    until: date | None = None,
    limit: int = 5000,
) -> dict:
    """Rebuild review operations from the durable raw-message archive.

    Imported documents may be removed from the Library, but their raw mobile
    messages remain the source of truth.  Reparse them oldest-first so a
    historical backfill reads exactly like the phone timeline and never
    recreates an operation that is still linked to a confirmed record.
    """
    query = db.query(MobileMessage).filter(
        MobileMessage.user_id == user.id,
        MobileMessage.imported_operation_id.is_(None),
        MobileMessage.received_at >= datetime.combine(since, datetime.min.time(), tzinfo=UTC),
    )
    if until is not None:
        query = query.filter(
            MobileMessage.received_at < datetime.combine(until + timedelta(days=1), datetime.min.time(), tzinfo=UTC),
        )
    rows = query.order_by(MobileMessage.received_at, MobileMessage.id).limit(limit).all()
    parsed_rows = []
    inputs = []
    owned_suffixes = _owned_account_suffixes(db, user.id)
    for message in rows:
        parsed = parse_financial_message(message.sender, message.body, _aware(message.received_at))
        if parsed is None:
            continue
        operation_type, feedback_key = _feedback_aware_operation_type(
            db, user.id, message.sender, message.body, parsed.operation_type, owned_suffixes,
        )
        parsed_rows.append(message)
        inputs.append(ImportedOperationInput(
            operation_type=operation_type,
            classification_key=feedback_key,
            description=parsed.description,
            amount=parsed.amount,
            currency=parsed.currency,
            transaction_date=parsed.transaction_date,
            card_last4=parsed.card_last4,
            confidence=parsed.confidence,
            source_text=parsed.source_text,
        ))
    if not inputs:
        return {"checked": len(rows), "reparsed": 0, "remaining": len(rows)}
    now = datetime.now(UTC)
    saved = save_batch(ImportBatchInput(
        filename=(
            f"wealthos-connect-reparse-{since:%Y%m%d}"
            f"-{until:%Y%m%d}-{now:%Y%m%dT%H%M%S}.sms.xml"
            if until is not None else
            f"wealthos-connect-reparse-{since:%Y%m%d}-{now:%Y%m%dT%H%M%S}.sms.xml"
        ),
        file_size=sum(len(message.body.encode("utf-8")) for message in parsed_rows),
        file_type="application/vnd.wealthos.sms+json",
        operations=inputs,
    ), db, user)
    for message, operation in zip(parsed_rows, saved["operations"], strict=True):
        message.imported_operation_id = operation["id"]
    db.commit()
    return {"checked": len(rows), "reparsed": len(parsed_rows),
            "remaining": len(rows) - len(parsed_rows), "batch_id": saved["id"]}


def refresh_incomplete_mobile_operations(
    *,
    db: Session,
    user: User,
    since: date = date(2026, 11, 1),
    until: date | None = None,
    limit: int = 5000,
) -> dict:
    """Reparse pending operations from their durable evidence text.

    A Library deletion can sever the optional MobileMessage link while the
    rebuilt review operation still retains its exact sender, timestamp and SMS
    body.  Read that evidence directly so incomplete rows are repairable even
    without the optional link.
    """
    candidates = (db.query(ImportedOperation)
        .join(ImportBatch, ImportBatch.id == ImportedOperation.batch_id)
        .filter(
            ImportBatch.user_id == user.id,
            ImportedOperation.status == "PENDING",
        )
        .order_by(ImportedOperation.id)
        .limit(limit)
        .all())
    rows = []
    for operation in candidates:
        try:
            missing = (
                operation.amount is None or not math.isfinite(float(operation.amount))
                or operation.amount <= 0 or not operation.currency
            )
        except (TypeError, ValueError, OverflowError):
            missing = True
        if missing:
            rows.append(operation)
    refreshed = 0
    unresolved_ids = []
    refreshed_ids = []
    owned_suffixes = _owned_account_suffixes(db, user.id)
    for operation in rows:
        try:
            received_at = datetime.fromisoformat(operation.transaction_date or "")
        except ValueError:
            received_at = datetime.now(UTC)
        received_at = _aware(received_at)
        evidence = (operation.source_text or "").split(" | ", 3)
        if len(evidence) == 4:
            sender, body = evidence[1], evidence[3]
        else:
            description = (operation.description or "").split(" · ", 1)
            sender = description[0]
            body = description[1] if len(description) == 2 else operation.source_text
        normalized_body = normalize(body or operation.description or operation.source_text)
        if is_sensitive_authentication_message(normalized_body):
            unresolved_ids.append(operation.id)
            continue
        parsed = parse_financial_message(sender, body or normalized_body, received_at)
        detected_amount = parsed.amount if parsed is not None else amount_from_evidence(
            operation.source_text, operation.description,
        )
        if detected_amount is None:
            unresolved_ids.append(operation.id)
            continue
        operation.amount = detected_amount
        if parsed is not None:
            feedback_type, feedback_key = _feedback_aware_operation_type(
                db, user.id, sender, body or normalized_body, parsed.operation_type, owned_suffixes,
            )
            if operation.manual_operation_type is None:
                operation.operation_type = feedback_type
            operation.classification_key = operation.classification_key or feedback_key
            operation.description = parsed.description
            operation.currency = parsed.currency
            operation.card_last4 = parsed.card_last4
            operation.confidence = parsed.confidence
            operation.source_text = parsed.source_text
        elif operation.currency is None:
            operation.currency = currency_from(normalized_body, detected_amount)
        refreshed += 1
        refreshed_ids.append(operation.id)
    db.commit()
    return {
        "checked": len(rows),
        "refreshed": refreshed,
        "remaining": len(rows) - refreshed,
        "refreshed_ids": refreshed_ids,
        "unresolved_ids": unresolved_ids,
    }


def reclassify_pending_outgoing_transfers(
    *,
    db: Session,
    user: User,
    since: date = date(2026, 11, 1),
    until: date | None = None,
    limit: int = 5000,
) -> dict:
    """Reclassify all unposted inbound funds and outbound transfers by ownership."""
    query = (db.query(ImportedOperation)
        .join(ImportBatch, ImportBatch.id == ImportedOperation.batch_id)
        .filter(
            ImportBatch.user_id == user.id,
            ImportedOperation.status == "PENDING",
            ImportedOperation.operation_type.in_(("Transfer", "Income")),
            ImportedOperation.manual_operation_type.is_(None),
        ))
    # Imported dates can be ISO or day-first depending on the historical
    # source. Comparing them as database strings silently skips values such as
    # 14/12/2026, so normalize each candidate before applying the date window.
    def operation_day(value: str | None) -> date | None:
        if not value:
            return None
        raw = value.strip()
        for parser in (
            lambda item: datetime.fromisoformat(item.replace("Z", "+00:00")).date(),
            lambda item: datetime.strptime(item[:10], "%d/%m/%Y").date(),
            lambda item: datetime.strptime(item[:10], "%d-%m-%Y").date(),
            lambda item: datetime.strptime(item[:8], "%d/%m/%y").date(),
            lambda item: datetime.strptime(item[:8], "%d-%m-%y").date(),
        ):
            try:
                return parser(raw)
            except ValueError:
                continue
        return None

    candidates = query.order_by(ImportedOperation.id).all()
    rows = []
    house_maid_keys = learned_house_maid_transfers(db, user.id)
    for operation in candidates:
        transaction_day = operation_day(operation.transaction_date)
        # Legacy phone imports used several date envelopes. An unparseable
        # date must not prevent a pending transfer from receiving the current
        # ownership rules; the operation remains a draft for human review.
        is_house_maid = described_d360_transfer_key(operation.description or "") in house_maid_keys
        if transaction_day is not None and transaction_day < since and not is_house_maid:
            continue
        if until is not None and transaction_day is not None and transaction_day > until:
            continue
        rows.append((operation, is_house_maid))
        if len(rows) >= limit:
            break
    owned_suffixes = _owned_account_suffixes(db, user.id)
    changed_ids = []
    for operation, is_house_maid in rows:
        evidence = (operation.source_text or "").split(" | ", 3)
        # The normalized description is the durable message text shown in the
        # review queue. Historical source_text envelopes changed shape across
        # connector versions, so using them first can accidentally classify
        # the envelope instead of the financial message itself.
        description_body = (operation.description or "").split(" · ", 1)[-1].strip()
        body = description_body or (evidence[3] if len(evidence) == 4 else operation.source_text or "")
        revised = "Expense" if is_house_maid else _owner_aware_operation_type(
            operation.operation_type, body, owned_suffixes,
        )
        if revised != operation.operation_type:
            operation.operation_type = revised
            changed_ids.append(operation.id)
    db.commit()
    return {"checked": len(rows), "reclassified": len(changed_ids), "reclassified_ids": changed_ids}


@router.post("/messages/reparse")
def reparse_mobile_messages(
    limit: int = Query(default=500, ge=1, le=5000),
    since: date = Query(default=date(2026, 11, 1)),
    until: date | None = Query(default=None),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    if until is not None and until < since:
        raise HTTPException(status_code=400, detail="The end date must not precede the start date.")
    restored = reparse_unlinked_mobile_messages(
        db=db, user=user, since=since, until=until, limit=limit,
    )
    refreshed = refresh_incomplete_mobile_operations(
        db=db, user=user, since=since, until=until, limit=limit,
    )
    reclassified = reclassify_pending_outgoing_transfers(
        db=db, user=user, since=since, until=until, limit=limit,
    )
    return {**restored, "incomplete": refreshed, "outgoing_transfers": reclassified}


@router.post("/messages/repair-incomplete")
def repair_incomplete_mobile_messages(
    since: date = Query(default=date(2026, 11, 1)),
    until: date | None = Query(default=None),
    limit: int = Query(default=5000, ge=1, le=5000),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    """Repair null and non-finite amounts with parser revision nonfinite-amount-v3."""
    if until is not None and until < since:
        raise HTTPException(status_code=400, detail="The end date must not precede the start date.")
    return refresh_incomplete_mobile_operations(
        db=db, user=user, since=since, until=until, limit=limit,
    )


@router.post("/messages/reclassify-transfers")
@router.post("/messages/reclassify-outgoing-transfers", include_in_schema=False)
def reclassify_transfers(
    limit: int = Query(default=5000, ge=1, le=5000),
    since: date = Query(default=date(2026, 11, 1)),
    until: date | None = Query(default=None),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    if until is not None and until < since:
        raise HTTPException(status_code=422, detail="until must be on or after since")
    return reclassify_pending_outgoing_transfers(
        db=db, user=user, since=since, until=until, limit=limit,
    )


@router.post("/messages/repair-operations")
def repair_specific_mobile_operations(
    operation_ids: list[int] = Body(embed=True, min_length=1, max_length=5000),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    """Repair exact visible review rows by ID; targeted-operation-ids-v1."""
    rows = (db.query(ImportedOperation)
        .join(ImportBatch, ImportBatch.id == ImportedOperation.batch_id)
        .filter(
            ImportBatch.user_id == user.id,
            ImportedOperation.status == "PENDING",
            ImportedOperation.id.in_(set(operation_ids)),
        )
        .all())
    refreshed_ids = []
    unresolved_ids = []
    owned_suffixes = _owned_account_suffixes(db, user.id)
    for operation in rows:
        evidence = (operation.source_text or "").split(" | ", 3)
        if len(evidence) == 4:
            sender, body = evidence[1], evidence[3]
        else:
            description = (operation.description or "").split(" · ", 1)
            sender = description[0]
            body = description[1] if len(description) == 2 else operation.source_text
        normalized_body = normalize(body or operation.description or operation.source_text)
        try:
            received_at = datetime.fromisoformat(operation.transaction_date or "")
        except ValueError:
            received_at = datetime.now(UTC)
        if is_sensitive_authentication_message(normalized_body):
            unresolved_ids.append(operation.id)
            continue
        parsed = parse_financial_message(sender, body or normalized_body, _aware(received_at))
        detected_amount = parsed.amount if parsed is not None else amount_from_evidence(
            operation.source_text, operation.description,
        )
        if detected_amount is None:
            unresolved_ids.append(operation.id)
            continue
        operation.amount = detected_amount
        if parsed is not None:
            feedback_type, feedback_key = _feedback_aware_operation_type(
                db, user.id, sender, body or normalized_body, parsed.operation_type, owned_suffixes,
            )
            if operation.manual_operation_type is None:
                operation.operation_type = feedback_type
            operation.classification_key = operation.classification_key or feedback_key
            operation.description = parsed.description
            operation.currency = parsed.currency
            operation.card_last4 = parsed.card_last4
            operation.confidence = parsed.confidence
            operation.source_text = parsed.source_text
        elif operation.currency is None:
            operation.currency = currency_from(normalized_body, detected_amount)
        refreshed_ids.append(operation.id)
    db.commit()
    return {
        "requested": len(set(operation_ids)),
        "found": len(rows),
        "refreshed": len(refreshed_ids),
        "refreshed_ids": refreshed_ids,
        "unresolved_ids": unresolved_ids,
    }


@router.post("/messages/batch")
def ingest_messages(
    payload: MobileMessageBatch,
    db: Session = Depends(get_db),
    device: MobileDevice = Depends(current_mobile_device),
):
    now = datetime.now(UTC)
    device.last_seen_at = now
    accepted_inputs: list[ImportedOperationInput] = []
    accepted_messages = []
    unparsed_messages = []
    duplicates = ignored = 0
    seen_source_ids: set[str] = set()
    seen_content_hashes: set[str] = set()
    allowlist = set(_effective_sender_allowlist(device))
    owned_suffixes = _owned_account_suffixes(db, device.user_id)
    for message in payload.messages:
        received_at = _aware(message.received_at).astimezone(UTC)
        if received_at > now + timedelta(minutes=10) or received_at < datetime(2010, 1, 1, tzinfo=UTC):
            ignored += 1
            continue
        if not sender_is_allowed(message.sender, allowlist):
            ignored += 1
            continue
        # Authentication secrets are rejected before hashing, parsing, or
        # durable storage.  They must never enter the raw-message archive or
        # the accounting review queue, even when the SMS also has an amount.
        if is_sensitive_authentication_message(message.body):
            ignored += 1
            continue
        content_hash = sha256(
            f"{message.sender.strip().casefold()}|{received_at.isoformat()}|{message.body.strip()}".encode("utf-8")
        ).hexdigest()
        # Large history exports can contain overlapping Google Messages
        # windows.  Detect duplicates inside the submitted batch before any
        # database write; otherwise one repeated row can roll back the whole
        # batch and make successfully submitted messages appear accounted for
        # even though they were never stored.
        if message.source_id in seen_source_ids or content_hash in seen_content_hashes:
            duplicates += 1
            continue
        seen_source_ids.add(message.source_id)
        seen_content_hashes.add(content_hash)
        exists = db.query(MobileMessage.id).filter(
            ((MobileMessage.device_id == device.id) & (MobileMessage.source_id == message.source_id))
            | ((MobileMessage.user_id == device.user_id) & (MobileMessage.content_hash == content_hash))
        ).first()
        if exists:
            duplicates += 1
            continue
        parsed = parse_financial_message(message.sender, message.body, received_at)
        if parsed is None:
            # Preserve every trusted sender message for later parser upgrades
            # and historical reconciliation instead of losing evidence.
            unparsed_messages.append((message, received_at, content_hash))
            continue
        operation_type, feedback_key = _feedback_aware_operation_type(
            db, device.user_id, message.sender, message.body, parsed.operation_type, owned_suffixes,
        )
        accepted_inputs.append(ImportedOperationInput(
            operation_type=operation_type,
            classification_key=feedback_key,
            description=parsed.description,
            amount=parsed.amount,
            currency=parsed.currency,
            transaction_date=parsed.transaction_date,
            card_last4=parsed.card_last4,
            confidence=parsed.confidence,
            source_text=parsed.source_text,
        ))
        accepted_messages.append((message, received_at, content_hash))
    batch_id = None
    if accepted_inputs:
        user = db.get(User, device.user_id)
        if user is None or not user.is_active:
            raise HTTPException(status_code=401, detail={"key": "mobile.account_unavailable"})
        saved = save_batch(ImportBatchInput(
            filename=f"wealthos-connect-{device.public_id}-{now:%Y%m%dT%H%M%S}.sms.xml",
            file_size=sum(len(message.body.encode("utf-8")) for message, _, _ in accepted_messages),
            file_type="application/vnd.wealthos.sms+json",
            operations=accepted_inputs,
        ), db, user)
        batch_id = saved["id"]
        try:
            for (message, received_at, content_hash), operation in zip(accepted_messages, saved["operations"], strict=True):
                db.add(MobileMessage(
                    user_id=device.user_id,
                    device_id=device.id,
                    source_id=message.source_id,
                    content_hash=content_hash,
                    sender=message.sender.strip(),
                    body=message.body.strip(),
                    received_at=received_at,
                    imported_operation_id=operation["id"],
                ))
            for message, received_at, content_hash in unparsed_messages:
                db.add(MobileMessage(
                    user_id=device.user_id,
                    device_id=device.id,
                    source_id=message.source_id,
                    content_hash=content_hash,
                    sender=message.sender.strip(),
                    body=message.body.strip(),
                    received_at=received_at,
                    imported_operation_id=None,
                ))
            device.last_sync_at = now
            db.commit()
        except IntegrityError:
            db.rollback()
            duplicates += len(accepted_messages) + len(unparsed_messages)
            accepted_inputs.clear()
            unparsed_messages.clear()
    else:
        for message, received_at, content_hash in unparsed_messages:
            db.add(MobileMessage(
                user_id=device.user_id,
                device_id=device.id,
                source_id=message.source_id,
                content_hash=content_hash,
                sender=message.sender.strip(),
                body=message.body.strip(),
                received_at=received_at,
                imported_operation_id=None,
            ))
        device.last_sync_at = now
        db.commit()
    if accepted_inputs and any(
        re.search(r"cash dividend|High-Yield payment", message.body, re.I)
        for message, _, _ in accepted_messages
    ):
        first_date = min(received_at for _, received_at, _ in accepted_messages).date()
        user = db.get(User, device.user_id)
        if user is not None:
            post_confirmed_distributions(since=first_date, db=db, user=user)
    submitted = len(payload.messages)
    accounted = len(accepted_inputs) + len(unparsed_messages) + duplicates + ignored
    return {
        "submitted": submitted,
        "accounted": accounted,
        "complete": accounted == submitted,
        "accepted": len(accepted_inputs),
        "captured": len(accepted_inputs) + len(unparsed_messages),
        "unparsed": len(unparsed_messages),
        "duplicates": duplicates,
        "ignored": ignored,
        "batch_id": batch_id,
        "review_required": bool(accepted_inputs),
    }


@router.post("/messages/history")
def ingest_message_history(
    payload: MobileMessageBatch,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    """Backfill a trusted Google Messages export through the normal bridge.

    The sender allowlist, OTP filter, content hash, parser and review queue are
    identical to live phone ingestion, so importing the same history again is
    safe and does not create duplicate operations.
    """
    device = (db.query(MobileDevice)
        .filter(MobileDevice.user_id == user.id, MobileDevice.status == "ACTIVE")
        .order_by(MobileDevice.activated_at.desc(), MobileDevice.id.desc())
        .first())
    if device is None:
        raise HTTPException(status_code=409, detail={"key": "mobile.no_active_device"})
    payload.history_sync = True
    return ingest_messages(payload=payload, db=db, device=device)


@router.post("/messages/post-confirmed-distributions")
def post_confirmed_distributions(
    since: Annotated[date, Query()] = date(2026, 11, 1),
    until: Annotated[date | None, Query()] = None,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    """Post exact broker-SMS dividend receipts into the brokerage ledger."""
    filters = [
        MobileMessage.user_id == user.id,
        MobileMessage.received_at >= datetime.combine(since, datetime.min.time(), tzinfo=UTC),
        MobileMessage.sender.ilike("%Abyan Trade%"),
    ]
    if until is not None:
        if until < since:
            raise HTTPException(status_code=422, detail="The end date cannot precede the start date.")
        filters.append(
            MobileMessage.received_at < datetime.combine(until + timedelta(days=1), datetime.min.time(), tzinfo=UTC)
        )
    rows = (db.query(MobileMessage)
        .filter(*filters)
        .order_by(MobileMessage.received_at, MobileMessage.id)
        .all())
    service = DistributionTrackingService(db, user.id)
    posted, skipped, results = 0, 0, []
    pattern = re.compile(r"cash dividend of\s+([0-9,.]+)\s+USD\s+from\s+([A-Z0-9.\-]+)", re.I)
    for message in rows:
        match = pattern.search(message.body)
        if match is None:
            yield_match = re.search(r"High-Yield payment of\s+\$([0-9,.]+)", message.body, re.I)
            if yield_match is None:
                continue
            portfolio = (db.query(Portfolio)
                .join(Entity, Entity.id == Portfolio.entity_id)
                .filter(Entity.user_id == user.id, Portfolio.name.ilike("%Abyan%"))
                .order_by(Portfolio.id.desc())
                .first())
            if portfolio is None:
                skipped += 1
                results.append({"message_id": message.id, "status": "portfolio_not_found"})
                continue
            amount = Decimal(yield_match.group(1).replace(",", ""))
            paid_on = (message.received_at + timedelta(hours=3)).date()
            period_match = re.search(r"Your\s+([A-Za-z]+\s+\d{4})\s+High-Yield", message.body, re.I)
            period_label = period_match.group(1) if period_match else paid_on.strftime("%B %Y")
            period = (period_match.group(1).replace(" ", "-").lower()
                      if period_match else paid_on.isoformat())
            reference = f"portfolio:{portfolio.id}:high-yield:{period}"
            entry = db.query(JournalEntry).filter(
                JournalEntry.user_id == user.id,
                JournalEntry.related_reference == reference,
            ).first()
            if entry is None:
                accounts = AccountResolver(db)
                entry = LedgerService(db).post(
                    user_id=user.id,
                    description=f"Abyan High-Yield payment · {period_label}",
                    transaction_date=datetime.combine(paid_on, datetime.min.time(), tzinfo=UTC),
                    lines=[
                        JournalLineInput(account_id=accounts.get_brokerage_cash_account().id, debit=amount),
                        JournalLineInput(account_id=accounts.get_dividend_income_account().id, credit=amount),
                    ],
                    related_reference=reference,
                )
                portfolio.cash_balance += amount
            if message.imported_operation_id and (operation := db.get(ImportedOperation, message.imported_operation_id)):
                operation.status = "CONFIRMED"
                operation.posting_reference = reference
                operation.matched_entity_type = "journal_entry"
                operation.matched_entity_id = entry.id
                operation.posted_at = datetime.now(UTC)
            posted += 1
            results.append({"message_id": message.id, "kind": "high_yield", "amount": amount,
                            "date": paid_on, "reference": reference})
            continue
        gross = Decimal(match.group(1).replace(",", ""))
        symbol = match.group(2).upper().rstrip(".")
        paid_on = (message.received_at + timedelta(hours=3)).date()
        security = db.query(Security).filter(Security.symbol == symbol, Security.is_active.is_(True)).first()
        if security is None:
            skipped += 1
            results.append({"message_id": message.id, "symbol": symbol, "status": "security_not_found"})
            continue
        candidates = (db.query(Portfolio, Position)
            .join(Entity, Entity.id == Portfolio.entity_id)
            .join(Position, Position.portfolio_id == Portfolio.id)
            .filter(Entity.user_id == user.id, Position.security_id == security.id)
            .all())
        if not candidates:
            skipped += 1
            results.append({"message_id": message.id, "symbol": symbol, "status": "portfolio_not_found"})
            continue
        portfolio, position = sorted(candidates, key=lambda row: ("abyan" not in row[0].name.casefold(), row[0].id))[0]
        announcement = (db.query(DistributionAnnouncement)
            .filter(DistributionAnnouncement.user_id == user.id,
                    DistributionAnnouncement.security_id == security.id,
                    DistributionAnnouncement.payment_date == paid_on)
            .order_by((DistributionAnnouncement.portfolio_id == portfolio.id).desc(), DistributionAnnouncement.id)
            .first())
        rate = Decimal(announcement.amount_per_unit) if announcement and announcement.amount_per_unit else Decimal("0")
        quantity = (gross / rate).quantize(Decimal("0.000001")) if rate > 0 else Decimal(position.quantity)
        result = service.record_confirmed_receipt(
            portfolio.id, security.id, paid_on, quantity, gross,
            source=f"Broker SMS confirmed · mobile message {message.id}",
        )
        reference = f"{security.symbol}·distribution:{result['announcement_id']}"
        if message.imported_operation_id and (operation := db.get(ImportedOperation, message.imported_operation_id)):
            operation.status = "CONFIRMED"
            operation.posting_reference = reference
            operation.matched_entity_type = "distribution_announcement"
            operation.matched_entity_id = result["announcement_id"]
            operation.posted_at = datetime.now(UTC)
        posted += 1
        results.append({"message_id": message.id, "symbol": symbol, "date": paid_on,
                        "gross": gross, "quantity": quantity, "reference": reference})
    db.commit()
    return {"posted": posted, "skipped": skipped, "results": results}
