"""Read-only December reconciliation of the confirmed Afaq distribution cash."""

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
import re

from sqlalchemy import or_, text

from app.accounting.models import BankAccount, JournalEntry, JournalLine
from app.document_imports.models import ImportBatch, ImportedOperation
from app.investing.models.investment_platform import InvestmentPlatform
from app.mobile_bridge.models import MobileMessage
from app.mobile_bridge.parser import amount_from_evidence, is_sensitive_authentication_message, normalize
from app.mobile_bridge.senders import sender_group


_SAUDI = timezone(timedelta(hours=3))
_SINCE = datetime(2026, 12, 1, tzinfo=_SAUDI)
_AMOUNT = Decimal("44.95")
_AFAQ = re.compile(r"afaq|afaqcapital|آفاق|افاق|صندوق مدفوع", re.I)
_BANK_IN = re.compile(r"حوالة.{0,40}واردة|ايداع|إيداع|تم اضافة|تم إضافة|incoming|credited|cash deposit", re.I | re.S)
_CASH_OUT = re.compile(r"سحب|استرداد|withdraw|cashs*out|redemption|حوالة", re.I)
_REQUEST = re.compile(r"جار[يٍ]|طلب|request|pending|under review", re.I)
_FINANCIAL_BANKS = {
    "snb", "sab", "bsf", "d360", "anb", "neo", "alrajhibank", "jazirabank", "bankalbilad",
    "riyadbank", "alinma", "emiratesnbd", "meemksa", "stcbank", "barq",
}


def _aware(stamp):
    if isinstance(stamp, str):
        try:
            stamp = datetime.fromisoformat(stamp)
        except ValueError:
            return None
    if stamp is None:
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC)


def audit_afaq_withdrawal(db):
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SET TRANSACTION READ ONLY"))
    dividend = db.get(JournalEntry, 1203)
    if dividend is None or not (dividend.related_reference or "").startswith("investment-platform-income:"):
        return {"status": "unverified_distribution"}
    uid = dividend.user_id
    platform = db.query(InvestmentPlatform).filter_by(user_id=uid, code="AFAQ").one_or_none()
    owner_bank = db.query(BankAccount).filter_by(id=2, user_id=uid).first()
    if (platform is None or owner_bank is None or not owner_bank.account_identifier.endswith("7304")
            or dividend.related_reference != f"investment-platform-income:{platform.id}:afaq-madfou:2026-11-30"):
        return {"status": "unverified_owner"}
    banks = db.query(BankAccount).filter_by(user_id=uid, currency_code="SAR").all()
    by_last4 = {end for end in (item.account_identifier[-4:] for item in banks) if end.isdigit()}

    coverage = set()
    unique = {}
    def check(origin, row_id, name, body, stamp, linked, detected_amount=None):
        stamp = _aware(stamp)
        if stamp is None or stamp < _SINCE or is_sensitive_authentication_message(body):
            return
        group = sender_group(name)
        if group in _FINANCIAL_BANKS or group == "afaqcapital":
            coverage.add(stamp.astimezone(_SAUDI).date().isoformat())
        afaq_named = group == "afaqcapital" or _AFAQ.search(body)
        normalized = normalize(body)
        if group == "afaqcapital" and not _CASH_OUT.search(normalized):
            return
        if group != "afaqcapital" and (group not in _FINANCIAL_BANKS or not _BANK_IN.search(normalized)):
            return
        amount = detected_amount or amount_from_evidence(normalized, normalized)
        if not afaq_named and amount != _AMOUNT:
            return
        masked = sorted(set(re.findall(r"(?<!d)d{4}(?!d)", normalized)) & by_last4 - {"2026", "2027"})
        stamp = stamp.astimezone(_SAUDI).isoformat(timespec="minutes")
        key = (stamp, group, str(amount), normalized)
        current = {"origin": origin, "id": row_id, "operation_id": linked, "sender": group,
                   "saudi_time": stamp, "amount": str(amount) if amount is not None else None,
                   "names_afaq": bool(afaq_named), "account_suffixes_seen": masked,
                   "request_wording": bool(_REQUEST.search(normalized))}
        unique.setdefault(key, current)

    mobile = db.query(MobileMessage).filter(MobileMessage.user_id == uid,
                                           MobileMessage.received_at >= _SINCE).all()
    for row in mobile:
        check("mobile", row.id, row.sender, row.body, row.received_at, row.imported_operation_id)
    drafts = (db.query(ImportedOperation).join(ImportBatch)
              .filter(ImportBatch.user_id == uid, ImportedOperation.transaction_date >= "2026-11-30").all())
    for row in drafts:
        parts = (row.source_text or "").split(" | ", 3)
        if len(parts) == 4:
            check("import", row.id, parts[1], parts[3], row.transaction_date, row.id, row.amount)

    journals = (db.query(JournalEntry).join(JournalLine)
                .filter(JournalEntry.user_id == uid, JournalEntry.transaction_date >= _SINCE,
                        or_(JournalLine.debit == _AMOUNT, JournalLine.credit == _AMOUNT,
                            JournalEntry.description.ilike("%afaq%"), JournalEntry.description.like("%آفاق%"),
                            JournalEntry.related_reference.ilike(f"%afaq%"))).order_by(JournalEntry.id).all())
    return {"status": "checked", "financial_dates": len(coverage), "last_message_day": max(coverage, default=None),
            "bank_and_platform_candidates": list(unique.values())[:20],
            "journal_candidates": [entry.id for entry in journals][:20]}
