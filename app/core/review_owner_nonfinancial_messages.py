"""Exclude definitively non-financial historical drafts from the owner's queue."""

from collections import Counter
from datetime import date, datetime, timedelta, timezone
import re

from app.core.approved_bank_queue_reconciliation import _bank
from app.core.models.user import User
from app.document_imports.models import ImportBatch, ImportedOperation
from app.mobile_bridge.parser import is_informational_message, is_sensitive_authentication_message, normalize


_SAUDI = timezone(timedelta(hours=3))
_FIRST = date(2026, 1, 1)
_LAST = date(2026, 11, 30)
_SETTLED = re.compile(
    r"(?<!لم )(?<!ما )\b(?:تم|لقد تم)\s+(?:خصم|[إا]يداع|إضافة|اضافة|استلام|شحن|دفع|سداد|تسديد|تحويل|شراء|بيع|رد|استرداد)"
    r"|(?:^|[.،;])\s*(?:مبلغ\s+)?(?:تم\s+)?(?:خصم|إيداع)\s+مبلغ"
    r"|(?<!لم )(?<!ما )\bتم\s+تنفيذ\s+(?:أمر\s+)?(?:شراء|بيع|تحويل|حوالة)"
    r"|\b(?:credited to|debited from|has been refunded|was deposited|payment successful|trade filled|"
    r"successfully transferred|successfully paid|successfully redeemed)\b",
    re.I,
)
_DECLINED = re.compile(
    r"^(?:(?:notification|alert|warning)\s*[:：]?\s*)?insufficient\s+(?:funds|balance)\b"
    r"|تم\s+رفض|(?:عملية|عمليه|معاملة|شراء|سداد|دفع|تحويل|حوالة|طلب).{0,26}مرفوض"
    r"|(?:لم|لن)\s+(?:يتم|تتم)\s+(?:تنفيذ|عملية|خصم|تحويل|سداد)"
    r"|(?:تعذ[رّ]+|فشل|فشلت|رفض).{0,35}(?:عملية|العملية|شراء|سداد|دفع|حوالة|تحويل|محاولة)"
    r"|\b(?:declined|failed|unsuccessful|rejected)\b.{0,30}\b(?:purchase|transaction|transfer|payment|withdrawal)\b"
    r"|\b(?:purchase|transaction|transfer|payment|withdrawal)\b.{0,40}\b(?:declined|failed|unsuccessful|rejected)\b",
    re.I,
)
_FINANCIAL_HEADER = re.compile(
    r"^(?:شراء|بيع|تسديد|سداد|حوالة|تحويل|إيداع|ايداع|سحب|توزيع|استرجاع|استرداد|راتب|رسوم)"
    r"|\b(?:account (?:was )?credited|account (?:was )?debited|incoming transfer|outgoing transfer|"
    r"cash dividend|cashback credited|purchase amount|refunded to|reversal amount|cash withdrawal)\b",
    re.I,
)
_NOTICE = re.compile(
    r"^(?:إشعار|اشعار)?\s*(?:الرصيد|رصيد الحساب)\s+(?:المتاح|الحالي|المتبقي|المتوفر)"
    r"|^(?:current|available|remaining)\s+balance\s*[:：]"
    r"|(?:تم\s+[إا]صدار|صدور|جاهزية)\s+كشف\s+(?:حساب|بطاقة|البطاقة)"
    r"|\b(?:statement (?:is available|is ready|has been issued)|payment reminder|balance alert)\b"
    r"|(?:تم\s+(?:تفعيل|إيقاف|إلغاء|تجميد|إلغاء\s+تجميد|تجديد))\s+(?:بطاقت|البطاقة|الحساب)"
    r"|(?:تنتهي|سينتهي|انتهاء|لتجديد)\s+(?:(?:صلاحية|عقد)\s+)?(?:بطاقت|البطاقة|الإيجار)"
    r"|(?:موعد\s+استحقاق|تذكير\s+(?:بسداد|بموعد|باستحقاق)|سيتم\s+خصم\s+القسط)"
    r"|\b(?:survey|unsubscribe|exclusive offer|activate your card|card is now (?:active|blocked|unblocked))\b"
    r"|(?:استبيان|تقييم\s+تجربتك|تقييم\s+الخدمة|إلغاء\s+الاشتراك|عرض\s+حصري|"
    r"عرض\s+لفترة\s+محدودة|اشترك\s+الآن|فعّل\s+بطاقت|تفعيل\s+بطاقتك|حدث\s+بياناتك|حدّث\s+بياناتك)",
    re.I,
)


def historical_exclusion_reason(body: str) -> str | None:
    # A labeled transaction reference is not a sign-in code. Other OTP wording
    # in the same notification still causes exclusion.
    auth_evidence = re.sub(r"\btransaction\s+code\s*[:：]\s*\d+\b", "", normalize(body), flags=re.I)
    if is_sensitive_authentication_message(auth_evidence):
        return "authentication"
    normalized = " ".join(normalize(body).split())
    if not normalized:
        return None
    if _SETTLED.search(normalized):
        return None
    if _DECLINED.search(normalized):
        return "declined"
    if is_informational_message(normalized):
        return "informational" if not _FINANCIAL_HEADER.search(normalized) else None
    if _NOTICE.search(normalized) and not _FINANCIAL_HEADER.search(normalized):
        return "informational"
    return None


def _local_day(value):
    try:
        stamp = datetime.fromisoformat(value or "")
    except ValueError:
        return None
    return (stamp.astimezone(_SAUDI) if stamp.tzinfo else stamp).date()


def _source_fields(row):
    evidence = (row.source_text or "").split(" | ", 3)
    if len(evidence) == 4:
        return evidence[0], evidence[3]
    return None, (row.description or "").partition(" · ")[2] or (row.description or "")


def exclude_owner_nonfinancial_messages(db):
    anchor = _bank(db, 2, "SNB", "7304")
    if anchor is None:
        return {"status": "unverified_owner"}
    owner_id = anchor.user_id
    db.query(User.id).filter(User.id == owner_id).with_for_update().one()
    drafts = (db.query(ImportedOperation).join(ImportBatch)
              .filter(ImportBatch.user_id == owner_id, ImportBatch.status != "REMOVED",
                      ImportedOperation.status.in_(("PENDING", "AWAITING_FINAL")),
                      ImportedOperation.posting_reference.is_(None), ImportedOperation.posted_at.is_(None))
              .with_for_update(of=ImportedOperation).all())
    excluded = Counter()
    affected = set()
    for row in drafts:
        source_stamp, body = _source_fields(row)
        day = _local_day(row.transaction_date) or _local_day(source_stamp)
        if day is None or not _FIRST <= day <= _LAST:
            continue
        reason = historical_exclusion_reason(body)
        if reason != "authentication" and row.manual_operation_type is not None:
            continue
        if reason:
            row.status = "IGNORED"
            affected.add(row.batch_id)
            excluded[reason] += 1
    db.flush()
    for batch_id in affected:
        if not db.query(ImportedOperation.id).filter_by(batch_id=batch_id, status="PENDING").first():
            db.get(ImportBatch, batch_id).status = "COMPLETED"
    remaining = (db.query(ImportedOperation.transaction_date).join(ImportBatch)
                 .filter(ImportBatch.user_id == owner_id, ImportBatch.status == "PENDING_REVIEW",
                         ImportedOperation.status == "PENDING").all())
    result = {
        "status": "complete", "excluded": sum(excluded.values()), "reasons": dict(excluded),
        "remaining_historical": sum(_FIRST <= day <= _LAST for stamp, in remaining if (day := _local_day(stamp))),
        "remaining_total": len(remaining),
    }
    db.commit()
    return result
