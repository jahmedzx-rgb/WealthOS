import logging
import re
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.accounting.application.transfer import TransferUseCase
from app.accounting.models.account import Account
from app.accounting.models.bank_account import BankAccount
from app.accounting.models.journal_entry import JournalEntry
from app.accounting.models.journal_line import JournalLine
from app.accounting.schemas.transfer import TransferRequest
from app.document_imports.models import ImportBatch, ImportedOperation
from app.investing.models.investment_platform import InvestmentPlatform


logger = logging.getLogger(__name__)
_RIYADH = timezone(timedelta(hours=3))

# Approved queue items matched to the Wadaie statement and, where available,
# the receiving bank statement. Only operation IDs and ledger references are
# stored here. The transaction evidence remains in the owner's review queue.
_EXISTING = {
    2505: (760,), 2504: (759,), 2503: (758,), 2683: (740,), 2501: (740,),
    2677: (757,), 2675: (756,), 2674: (755,), 2673: (754,), 2977: (826,),
    3017: (825,), 2990: (236, 237), 3021: (753,), 2967: (824,), 2965: (743,),
    2964: (742,), 3007: (823,), 3000: (822,), 2999: (821,),
}
_NEW = (
    2502, 2500, 2499, 2507, 2682, 2681, 2680, 2676, 2671, 2670, 2668, 2667,
    2988, 2987, 2986, 3020, 2985, 2984, 2983, 2982, 2981, 3019, 2980, 2979,
    2978, 2976, 2975, 2974, 2973, 2972, 3018, 2971, 2991, 2966, 3016, 3015,
    2963, 2962, 2961, 2960, 2959, 2958, 2957, 2956, 2955, 2954, 2953, 2952,
    2951, 2950, 2949, 3014, 2948, 2947, 2946, 2945, 2944, 3013, 2943, 2942,
    2941, 2940, 2939, 2938, 2937, 2936, 2935, 2934, 2933, 2932, 3012, 2931,
    2930, 2929, 2928, 3011, 3010, 3009, 3008, 3006, 3005, 3003, 3002, 3001,
    2679,
)
_SALARY_TOPUPS = {2501, 2683, 2679}
_BANKS = {"0202": "BSF", "2305": "SNB", "3025": "meem", "7304": "SNB", "6042": "D360"}
_CASHOUT = re.compile(
    r"حوالة مالية صادرة\s+من حساب:\s*3774\*\*\s+إلى حساب:\s*(\d{4})\*\*"
    r"\s+القيمة:\s*SAR\s+([\d,]+\.\d{2})\s+في:\s*(2026-\d\d-\d\d \d\d:\d\d:\d\d)"
    r"\s+الرقم المرجعي:\s*(\d+)\s*$"
)
_TOPUP = re.compile(r"تم إيداع مبلغ\s+([\d,]+\.\d{2})\s+لحسابك في منصة ودائع")


def _statement_evidence(operation: ImportedOperation) -> tuple[str, datetime, bool]:
    sender, _, body = operation.description.partition(" · ")
    topup = operation.id in _SALARY_TOPUPS
    if sender.casefold() != "wadaie" or (
        operation.currency != "SAR" and not (topup and operation.currency is None)
    ):
        raise ValueError("Unexpected sender or currency")
    if topup:
        match = _TOPUP.search(body)
        if match is None or not operation.transaction_date:
            raise ValueError("Missing funding evidence")
        suffix = "7304"
        amount = match[1]
        date = datetime.fromisoformat(operation.transaction_date)
        if date.tzinfo is None:
            raise ValueError("Missing funding timezone")
    else:
        match = _CASHOUT.fullmatch(body.strip())
        if match is None:
            raise ValueError("Missing cashout evidence")
        suffix, amount, stamp, _ = match.groups()
        date = datetime.fromisoformat(stamp).replace(tzinfo=_RIYADH)
        if operation.id == 3006:
            # The recipient statement cleared this cashout on the following day.
            date += timedelta(days=1)
    if operation.amount != Decimal(amount.replace(",", "")) or operation.amount <= 0 or suffix not in _BANKS:
        raise ValueError("Unexpected amount or bank account")
    return suffix, date, topup


def _bank_movement(db: Session, owner_id: int, entry_ids: tuple[int, ...]) -> Decimal:
    lines = (
        db.query(JournalLine.debit, JournalLine.credit)
        .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
        .join(Account, Account.id == JournalLine.account_id)
        .filter(JournalEntry.user_id == owner_id, JournalEntry.id.in_(entry_ids), Account.code == 1120)
        .all()
    )
    return sum((debit - credit for debit, credit in lines), start=Decimal("0.00"))


def _linked_entry(db: Session, operation: ImportedOperation, owner_id: int, topup: bool) -> int | None:
    existing_ids = _EXISTING.get(operation.id)
    if existing_ids is None:
        return None
    if _bank_movement(db, owner_id, existing_ids) != operation.amount * (-1 if topup else 1):
        raise ValueError("The existing journal differs from the message")
    return existing_ids[0]


def _confirm(db: Session, operation: ImportedOperation, journal_id: int, bank_id: int) -> None:
    operation.operation_type = "Transfer"
    operation.currency = "SAR"
    operation.status = "CONFIRMED"
    operation.posting_reference = f"transfer:{journal_id}"
    operation.matched_entity_type = "BANK_ACCOUNT"
    operation.matched_entity_id = bank_id
    operation.posted_at = datetime.now(UTC)
    db.flush()
    if db.query(ImportedOperation.id).filter_by(batch_id=operation.batch_id, status="PENDING").first() is None:
        operation.batch.status = "COMPLETED"
    db.commit()


def reconcile_statement_verified_wadaie_queue(db: Session) -> dict:
    anchor = db.get(JournalEntry, 740)
    if anchor is None or anchor.related_reference != "account-transfer:imported:2212":
        return {"linked": 0, "posted": 0, "held": []}
    owner_id = anchor.user_id
    platform = db.query(InvestmentPlatform).filter_by(
        user_id=owner_id, code="WADAIE", currency_code="SAR", is_active=True,
    ).one_or_none()
    if platform is None:
        return {"linked": 0, "posted": 0, "held": []}
    platform_id = platform.id
    banks = {}
    for bank in db.query(BankAccount).filter_by(user_id=owner_id, currency_code="SAR").all():
        suffix = re.sub(r"\D", "", bank.account_identifier or "")[-4:]
        if suffix in _BANKS and bank.bank_name.casefold() == _BANKS[suffix].casefold():
            banks.setdefault(suffix, []).append(bank.id)

    result = {"linked": 0, "posted": 0, "held": []}
    for operation_id in [*_EXISTING, *_NEW]:
        operation = (
            db.query(ImportedOperation)
            .join(ImportBatch)
            .filter(ImportedOperation.id == operation_id, ImportBatch.user_id == owner_id)
            .with_for_update(of=ImportedOperation)
            .one_or_none()
        )
        if operation is None or operation.status != "PENDING":
            continue
        try:
            suffix, date, topup = _statement_evidence(operation)
            if len(banks.get(suffix, [])) != 1:
                raise ValueError("Bank account could not be resolved uniquely")
            bank_id = banks[suffix][0]
            journal_id = _linked_entry(db, operation, owner_id, topup)
            if journal_id is not None:
                _confirm(db, operation, journal_id, bank_id)
                result["linked"] += 1
                continue
            idempotent = db.query(JournalEntry.id).filter_by(
                user_id=owner_id, related_reference=f"account-transfer:imported:{operation_id}",
            ).scalar()
            if idempotent is not None:
                if _bank_movement(db, owner_id, (idempotent,)) != operation.amount * (-1 if topup else 1):
                    raise ValueError("Previous transfer amount differs from the message")
                _confirm(db, operation, idempotent, bank_id)
                result["linked"] += 1
                continue
            entry = TransferUseCase(db, owner_id).execute(TransferRequest(
                from_account_code=1120 if topup else 1130,
                to_account_code=1130 if topup else 1120,
                from_bank_account_id=bank_id if topup else None,
                to_bank_account_id=None if topup else bank_id,
                from_investment_platform_id=None if topup else platform_id,
                to_investment_platform_id=platform_id if topup else None,
                imported_operation_id=operation.id,
                amount=operation.amount,
                transaction_date=date,
                description=operation.description.replace("\n", " ")[:255],
            ))
            _confirm(db, operation, entry.id, bank_id)
            result["posted"] += 1
        except ValueError as exc:
            db.rollback()
            logger.warning("Wadaie reconciliation deferred operation %s: %s", operation_id, exc)
            result["held"].append(operation_id)
        except SQLAlchemyError:
            db.rollback()
            logger.error("Wadaie reconciliation database failure for operation %s", operation_id)
            result["held"].append(operation_id)
    db.rollback()
    logger.info("Wadaie queue reconciliation: %s", result)
    return result
