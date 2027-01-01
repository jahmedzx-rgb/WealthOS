from collections import Counter, defaultdict
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
import re

from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.accounting.models import BankAccount, JournalEntry, JournalLine
from app.accounting.models.credit_card_account import CreditCardAccount
from app.accounting.services.card_statement_service import SAUDI, aware
from app.document_imports.models import ImportBatch, ImportedOperation
from app.mobile_bridge.parser import is_sensitive_authentication_message, normalize
from app.mobile_bridge.senders import sender_group


class VerifiedQueueLink(BaseModel):
    operation_id: int = Field(gt=0)
    journal_id: int = Field(gt=0)


class PostedQueueMatchRequest(BaseModel):
    date_from: date
    date_to: date
    preview: bool = True
    verified_links: list[VerifiedQueueLink] = Field(default_factory=list, max_length=250)


_IMPORTED_REFERENCE = re.compile(r"(?:account-transfer|bank-income:\d+|deposit-income):imported:(\d+)$")
_CARD_PAYMENT = re.compile(r"credit-card-sadad:(\d+):(\d+)$")
_BANK_PAYMENT = re.compile(r"credit-card-payment:(\d+)$")
_BANK_PAYMENT_MEMO = re.compile(r"^SADAD · (.+?) •• (\d{4}) to •• (\d{4}) · confirmed receipt (\d{4}-\d{2}-\d{2})$")
_RECEIPT_DAY = re.compile(r"confirmed receipt (\d{4}-\d{2}-\d{2})$")
_STATEMENT_CARD_PAYMENT = re.compile(
    r"^SADAD · SNB (\d{4}) to ENBD (\d{4}) · confirmed receipt \d{4}-\d{2}-\d{2}$"
)
_SADAD = re.compile(r"سداد[\s:]+(?:فاتورة|فاتوره)|bill\s*payment|sadad", re.I)
_BILLER_125 = re.compile(
    r"(?:مفوتر|biller)\s*[:\s-]*125\b|\bEmirates\s+NBD\s+Payments\b|مدفوعات\s+بنك\s+ال[اأإ]\s*مارات",
    re.I,
)
_BANK_NOTICE_AMOUNT = re.compile(r"(?:مبلغ|amount)\s*:\s*SAR\s*([\d,]+(?:\.\d{1,2})?)\b", re.I)
_BANK_NOTICE_SUFFIX = re.compile(r"(?:\bfrom|من)\s*:\s*[*x•]*(\d{4})(?!\d)", re.I)
_CARD_SUFFIX = re.compile(r"(?:بطاقة|بطاقه|card)[^0-9\n]{0,32}(\d{4})(?!\d)", re.I)
_ENBD_SENDER = re.compile(r"^(?:emirates\s*nbd|emiratesnbdsa|enbd)\s*·", re.I)
_ENBD_RECEIPT = re.compile(r"تأكيد\s+السداد|تم\s+استلام\s+(?:السداد|دفعة)|payment\s+(?:received|confirmation)", re.I)
_NOTICE_RECEIPT_DATE = re.compile(r"(?:^|\s)(?:في|date|on)\s*:\s*(\d{2}[-/]\d{2}[-/]\d{4})\b", re.I)
_NONFINANCIAL = re.compile(r"رفض|مرفوض|فشل|declined|rejected|unsuccessful|reversal|عكس\s+السداد", re.I)
_STATEMENT_MERCHANT = re.compile(r"^(.+?)\s*·\s*Statement card •• (\d{4})\s*·\s*bank posting \d{4}-\d{2}-\d{2}$", re.I)
_NOTICE_MERCHANT = re.compile(r"(?:^|[\r\n])\s*(?:لدى|at)\s*:\s*([^\r\n]+)", re.I)
_SNB_PURCHASE_MERCHANT = re.compile(r"(?:^|[\r\n])[ \t]*من[ \t]+([^\r\n]+)")
_SNB_STATEMENT_PURCHASE_PREFIX = re.compile(r"^(?:(?:MADA|Apple)\s+)?(?:LOC\s+PURCH|LOCAL\s+E-COMM)\s+", re.I)
_SNB_PURCHASE_CARD = re.compile(r"(?:(?:بطاقة\s+)?[اإأ]ئتمانية)\s*\*{2,}\s*(\d{4})(?!\d)")
_PURCHASE_WORD = re.compile(r"شراء|purchase", re.I)
_LOCATION_TOKENS = {"sau", "are", "usa", "gbr", "yanbu", "riyadh", "jeddah", "makkah", "madina",
                    "dammam", "taif", "dubai", "yan", "bu", "riy", "adh", "jed", "dah", "abha", "mad", "ina"}


def _memo(value: str) -> str:
    return " ".join(normalize(value).casefold().split())


def _operation_day(value: str | None) -> date | None:
    try:
        stamp = datetime.fromisoformat(value or "")
    except ValueError:
        return None
    return stamp.astimezone(SAUDI).date() if stamp.tzinfo else stamp.date()


def _receipt_day(body: str, default: date) -> date | None:
    match = _NOTICE_RECEIPT_DATE.search(body)
    if not match:
        return default
    try:
        return datetime.strptime(match[1].replace("/", "-"), "%d-%m-%Y").date()
    except ValueError:
        return None


def _merchant_tokens(merchant: str) -> tuple[str, ...]:
    return tuple(re.findall(r"[^\W_]+", normalize(merchant).casefold()))


def _merchant_matches(notice: tuple[str, ...], statement: tuple[str, ...]) -> bool:
    if sum(map(len, notice)) < 3 or statement[:len(notice)] != notice:
        return False
    return all(token in _LOCATION_TOKENS or (token.isdigit() and len(token) == 3)
               for token in statement[len(notice):])


def _bank_sender(value: str) -> str:
    key = sender_group(value)
    return "jazirabank" if key == "ajb" else key


def _confirm_links(db, user_id, matches):
    batch_ids = set()
    for op, entry, _ in matches:
        op.status = "CONFIRMED"
        op.posting_reference = entry.related_reference
        op.matched_entity_type = "journal_entry"
        op.matched_entity_id = entry.id
        op.posted_at = entry.created_at or datetime.now(UTC)
        batch_ids.add(op.batch_id)
    if batch_ids:
        db.flush()
        active_ids = {batch_id for batch_id, in db.query(ImportedOperation.batch_id)
                      .filter(ImportedOperation.batch_id.in_(batch_ids), ImportedOperation.status == "PENDING")
                      .group_by(ImportedOperation.batch_id)}
        completed = batch_ids - active_ids
        if completed:
            db.query(ImportBatch).filter(ImportBatch.user_id == user_id, ImportBatch.id.in_(completed)).update(
                {ImportBatch.status: "COMPLETED"}, synchronize_session=False)
    db.commit()


def _verified_card_links(links, operations, entries, amounts, cards, banks):
    pending = {op.id: op for op in operations}
    if len({link.operation_id for link in links}) != len(links):
        raise ValueError("A draft was selected more than once.")
    matches = []
    for link in links:
        op, entry = pending.get(link.operation_id), entries.get(link.journal_id)
        if op is None or entry is None or op.currency != "SAR" or op.amount not in amounts[entry.id]:
            raise ValueError(f"Draft {link.operation_id} and journal {link.journal_id} do not have the same amount or are no longer available.")
        body = normalize(op.description)
        sender, separator, _ = body.partition(" · ")
        sab_sender = bool(separator and _bank_sender(sender) == "sab")
        snb_sender = bool(separator and _bank_sender(sender) == "snb")
        sab_bank_notice = re.search(r"تسديد.*?\bمن\s*:\s*\*+(\d{3,4})(?!\d)", body, re.S) if sab_sender else None
        bank_memo = _BANK_PAYMENT_MEMO.fullmatch(entry.description) if sab_bank_notice else None
        sab_bank_receipt = bool(bank_memo and bank_memo[2].endswith(sab_bank_notice[1]))
        snb_receipt = snb_sender and bool(re.search(r"سداد\s+بطاقة\s+ائتمانية", body))
        receipt = bool(_ENBD_RECEIPT.search(body) or sab_bank_receipt or snb_receipt)
        card_match = _CARD_PAYMENT.fullmatch(entry.related_reference)
        reference = re.fullmatch(r"credit-card-(expense|payment):(\d+)", entry.related_reference)
        cash_advance = re.fullmatch(r"credit-card-cash-advance:(\d+):bank:(\d+)", entry.related_reference)
        funded = card_match and not receipt
        card_id = int(card_match[1 if funded else 2]) if card_match else int(reference[2]) if reference else None
        if cash_advance:
            card_id = int(cash_advance[1])
        card = cards.get(card_id)
        entry_day = aware(entry.transaction_date).astimezone(SAUDI).date()
        journal_receipt = _RECEIPT_DAY.search(entry.description) if receipt else None
        if journal_receipt:
            entry_day = date.fromisoformat(journal_receipt[1])
        notice_day = _operation_day(op.transaction_date)
        if receipt and notice_day:
            notice_day = _receipt_day(body, notice_day)
        valid_direction = bool(card_match or (reference and (reference[1] == "payment") == receipt))
        suffixes = set(_CARD_SUFFIX.findall(body))
        enbd_notice = (card and card.issuer_bank.casefold() == "enbd" and card.last4 in {"2750", "0972"}
                       and _ENBD_SENDER.search(body) and suffixes & {"2750", "0972"})
        if receipt:
            suffixes.update(re.findall(r"\(\*{2,}(\d{4})\)", body))
        sab_suffixes = {"3993", "1983"} if receipt else {"3993"}
        sab_notice = (card and card.issuer_bank.casefold() == "sab" and card.last4 == "3993"
                      and sab_sender and suffixes & sab_suffixes)
        if sab_sender and card and card.issuer_bank.casefold() == "snb" and not receipt and reference and reference[1] == "payment":
            bank_memo = _BANK_PAYMENT_MEMO.fullmatch(entry.description)
            source = re.search(r"سداد\s+فاتورة\s+من\s*:\s*\*+(\d{3,4})\s+مفوتر\s*:\s*016\b", body)
            sab_notice = valid_direction = bool(bank_memo and bank_memo[1].casefold() == "sab" and source
                and bank_memo[2].endswith(source[1]) and bank_memo[3] == card.last4)
        if cash_advance and sab_sender and card and card.issuer_bank.casefold() == "sab":
            bank = banks.get(int(cash_advance[2]))
            credited = re.search(r"تم\s+تحويل\s+(?:الى|إلى)\s+حسابك\s+\**(\d{3,4})\b", body)
            sab_notice = valid_direction = bool(bank and bank.bank_name.casefold() == "sab" and credited
                and bank.account_identifier.endswith(credited[1]) and entry.description.startswith("SAB statement · credit balance "))
        snb_notice = False
        if snb_sender and card and card.issuer_bank.casefold() == "snb" and card.last4 in suffixes:
            suffix = re.search(r"حساب\s*\*+\s*(\d{4})(?!\d)", body)
            if cash_advance and suffix and re.search(r"سحب\s+من\s+بطاقة\s+ائتمانية", body):
                bank = banks.get(int(cash_advance[2]))
                snb_notice = valid_direction = bool(bank and bank.account_identifier.endswith(suffix[1]))
            elif snb_receipt and reference and reference[1] == "payment" and suffix:
                snb_notice = bool(re.search(rf"from\s+{suffix[1]}\s+to\s+{card.last4}\b", entry.description, re.I)
                                  or re.fullmatch(rf"SNB statement · سداد بطاقة {card.last4} من (?:الرواتب|الجاري) {suffix[1]} · \d{{2}}/\d{{2}}/\d{{4}}", entry.description))
            elif funded and notice_day == entry_day and _SADAD.search(body) and re.search(r"مفوتر\s*:?\s*029\b", body):
                recipient = cards.get(int(card_match[2]))
                snb_notice = bool(recipient and recipient.issuer_bank.casefold() == "sab" and re.fullmatch(
                    rf"SADAD · SNB {card.last4} to SAB {recipient.last4} · confirmed receipt {entry_day}", entry.description,
                ))
        if (not (enbd_notice or sab_notice or snb_notice)
                or not valid_direction or not notice_day or abs((notice_day - entry_day).days) > 2
                or is_sensitive_authentication_message(op.description) or is_sensitive_authentication_message(op.source_text)
                or _NONFINANCIAL.search(body)):
            raise ValueError(f"Draft {op.id} does not match the card, direction, or date of journal {entry.id}.")
        matches.append((op, entry, receipt))
    return matches


def reconcile_posted_queue(db: Session, user_id: int, request: PostedQueueMatchRequest) -> dict:
    if request.date_to < request.date_from:
        raise ValueError("Select a valid review period.")
    pending = (db.query(ImportedOperation).join(ImportBatch)
               .filter(ImportBatch.user_id == user_id, ImportBatch.status == "PENDING_REVIEW",
                       ImportedOperation.status == "PENDING",
                       ImportedOperation.transaction_date >= request.date_from.isoformat(),
                       ImportedOperation.transaction_date < request.date_to.isoformat() + "\uffff"))
    operations = (pending.order_by(ImportedOperation.id) if request.preview else
                  pending.order_by(ImportedOperation.id).with_for_update(of=ImportedOperation)).all()
    # Source-linked entries carry an exact operation ID. Date and amount are used
    # only with independent evidence for entries posted from bank statements.
    journals = (db.query(JournalEntry).filter(JournalEntry.user_id == user_id,
                                            JournalEntry.related_reference.is_not(None)).all())
    source_entries = defaultdict(list)
    for entry in journals:
        if match := _IMPORTED_REFERENCE.fullmatch(entry.related_reference):
            source_entries[int(match[1])].append(entry)
    by_id = {entry.id: entry for entry in journals}
    first = datetime.combine(request.date_from - timedelta(days=2), time.min, SAUDI)
    last = datetime.combine(request.date_to + timedelta(days=3), time.min, SAUDI)
    lines = (db.query(JournalLine.journal_entry_id, JournalLine.debit, JournalLine.credit)
             .join(JournalEntry).filter(JournalEntry.user_id == user_id,
                                       JournalEntry.transaction_date >= first, JournalEntry.transaction_date < last).all())
    amounts = defaultdict(set)
    for entry_id, debit, credit in lines:
        amounts[entry_id].update(value for value in (debit, credit) if value > 0)
    cards = {card.id: card for card in db.query(CreditCardAccount).filter_by(user_id=user_id, currency_code="SAR")}
    if request.verified_links:
        banks = {bank.id: bank for bank in db.query(BankAccount).filter_by(user_id=user_id, currency_code="SAR")}
        matches = _verified_card_links(request.verified_links, operations, by_id, amounts, cards, banks)
        if not request.preview:
            _confirm_links(db, user_id, matches)
        return {"pending": len(operations) if request.preview else pending.count(),
                "matched": len(matches), "linked": 0 if request.preview else len(matches),
                "emirates_sadad": sum(receipt for _, _, receipt in matches),
                "emirates_journals": len({entry.id for _, entry, _ in matches}),
                "emirates_linked_journals": 0, "emirates_total_journals": 0, "emirates_purchases": 0}
    known_sadads = defaultdict(set)
    known_snb_preposting_sadads = defaultdict(set)
    known_bank_sadads = defaultdict(set)
    known_receipts = defaultdict(set)
    known_purchases = defaultdict(list)
    known_snb_purchases = defaultdict(list)
    snb_purchase_ids = set()
    enbd_journal_ids = set()
    memos = defaultdict(set)
    for entry_id, values in amounts.items():
        entry = by_id.get(entry_id)
        if not entry:
            continue
        reference = entry.related_reference or ""
        if reference.startswith(("opening-", "reversal:", "reverse:", "void:")):
            continue
        day = aware(entry.transaction_date).astimezone(SAUDI).date()
        memo = _memo(entry.description)
        if len(memo) >= 42 and re.search(r"\bSAR\b|ريال", memo, re.I):
            for amount in values:
                memos[day, amount, memo].add(entry.id)
        if reference.startswith("credit-card-expense:") and (merchant := _STATEMENT_MERCHANT.match(entry.description)):
            card = cards.get(int(reference.split(":")[-1])) if reference.split(":")[-1].isdigit() else None
            if card and card.last4 == merchant[2]:
                if card.issuer_bank.casefold() == "enbd" and card.last4 in {"2750", "0972"}:
                    for amount in values:
                        known_purchases[day, amount].append((entry.id, _merchant_tokens(merchant[1])))
                elif card.issuer_bank.casefold() == "snb" and (prefix := _SNB_STATEMENT_PURCHASE_PREFIX.match(merchant[1])):
                    snb_purchase_ids.add(entry.id)
                    trader = "".join(_merchant_tokens(merchant[1][prefix.end():]))
                    for amount in values:
                        known_snb_purchases[card.last4, day, amount].append((entry.id, trader))
        card_match = _CARD_PAYMENT.fullmatch(reference)
        receipt_match = _RECEIPT_DAY.search(entry.description)
        bank_match = _BANK_PAYMENT.fullmatch(reference)
        bank_memo = _BANK_PAYMENT_MEMO.fullmatch(entry.description) if bank_match else None
        if not receipt_match or not (card_match or bank_memo):
            continue
        if card_match:
            payer, recipient = (cards.get(int(part)) for part in card_match.groups())
            if not payer:
                continue
        else:
            recipient = cards.get(int(bank_match[1]))
            if not recipient or recipient.last4 != bank_memo[3]:
                continue
        if not recipient or recipient.issuer_bank.casefold() != "enbd" or recipient.last4 not in {"2750", "0972"}:
            continue
        receipt_day = date.fromisoformat(receipt_match[1])
        statement_payment = _STATEMENT_CARD_PAYMENT.fullmatch(entry.description) if card_match else None
        matched_statement_cards = bool(
            statement_payment and payer.issuer_bank.casefold() == "snb"
            and statement_payment.groups() == (payer.last4, recipient.last4)
        )
        enbd_journal_ids.add(entry.id)
        for amount in values:
            if card_match:
                known_sadads[payer.last4, day, amount].add(entry.id)
                # The source statement can post on the day after the SADAD notice.
                if matched_statement_cards:
                    known_snb_preposting_sadads[payer.last4, day - timedelta(days=1), amount].add(entry.id)
            else:
                known_bank_sadads[_bank_sender(bank_memo[1]), day, amount].add((bank_memo[2], entry.id))
            known_receipts[receipt_day, amount].add(entry.id)
            # Emirates can send its confirmation a day after the statement credit.
            if matched_statement_cards:
                known_receipts[receipt_day + timedelta(days=1), amount].add(entry.id)

    pending_memos = Counter((_operation_day(op.transaction_date), op.amount, _memo(op.description))
                            for op in operations if op.currency == "SAR" and op.amount)
    matches = []
    purchase_claims = defaultdict(list)
    for op in operations:
        if is_sensitive_authentication_message(op.description) or is_sensitive_authentication_message(op.source_text):
            continue
        memo_key = (_operation_day(op.transaction_date), op.amount, _memo(op.description))
        day, amount, _ = memo_key
        explicit = {entry.id for entry in source_entries[op.id]}
        if op.matched_entity_type == "journal_entry" and op.matched_entity_id in by_id:
            entry = by_id[op.matched_entity_id]
            if op.posting_reference and op.posting_reference == entry.related_reference:
                explicit.add(entry.id)
        if len(explicit) == 1:
            matches.append((op, by_id[next(iter(explicit))], False))
            continue
        if explicit or op.currency != "SAR" or amount is None or not day:
            continue
        body = normalize(op.description)
        matching_payment = set()
        if not _NONFINANCIAL.search(body):
            if _SADAD.search(body) and _BILLER_125.search(body):
                sender, separator, notice = body.partition(" · ")
                for last4 in set(_CARD_SUFFIX.findall(body)):
                    matching_payment.update(known_sadads[last4, day, amount])
                    if separator and _bank_sender(sender) == "snb":
                        matching_payment.update(known_snb_preposting_sadads[last4, day, amount])
                bank_amount = _BANK_NOTICE_AMOUNT.search(notice)
                bank_suffix = _BANK_NOTICE_SUFFIX.search(notice)
                if separator and not _CARD_SUFFIX.search(notice) and bank_amount and Decimal(bank_amount[1].replace(",", "")) == amount:
                    matching_payment.update(entry_id for last4, entry_id in known_bank_sadads[_bank_sender(sender), day, amount]
                                            if bank_suffix is None or bank_suffix[1] == last4)
            if (_ENBD_SENDER.search(body) and _ENBD_RECEIPT.search(body)
                    and set(_CARD_SUFFIX.findall(body)) & {"2750", "0972"}):
                matching_payment.update(known_receipts[_receipt_day(body, day), amount])
        if len(matching_payment) == 1:
            matches.append((op, by_id[next(iter(matching_payment))], True))
        elif not matching_payment and pending_memos[memo_key] == 1 and len(memos[memo_key]) == 1:
            matches.append((op, by_id[next(iter(memos[memo_key]))], False))
        elif (not matching_payment and _ENBD_SENDER.search(body) and _PURCHASE_WORD.search(body)
              and not _NONFINANCIAL.search(body) and set(_CARD_SUFFIX.findall(body)) & {"2750", "0972"}
              and (merchant := _NOTICE_MERCHANT.search(body))):
            notice = _merchant_tokens(merchant[1])
            purchase_ids = {entry_id for entry_id, posted_merchant in known_purchases[day, amount]
                            if _merchant_matches(notice, posted_merchant)}
            if len(purchase_ids) == 1:
                purchase_claims[next(iter(purchase_ids))].append(op)
        elif not matching_payment and op.operation_type == "Expense" and not _NONFINANCIAL.search(body):
            sender, separator, notice = body.partition(" · ")
            if (separator and _bank_sender(sender) == "snb" and notice.startswith("شراء")
                    and (card_suffix := _SNB_PURCHASE_CARD.search(notice))
                    and (merchant := _SNB_PURCHASE_MERCHANT.search(notice))):
                trader = "".join(_merchant_tokens(merchant[1]))
                if len(trader) >= 4:
                    purchase_ids = {entry_id for entry_id, posted_trader in known_snb_purchases[card_suffix[1], day, amount]
                                    if posted_trader.startswith(trader)}
                    if len(purchase_ids) == 1:
                        purchase_claims[next(iter(purchase_ids))].append(op)

    # Repeated same-day card purchases can have identical amounts. Only accept
    # one unambiguous source notice for a single posted statement purchase.
    used_entry_ids = {entry.id for _, entry, _ in matches}
    if purchase_claims:
        used_entry_ids.update(entry_id for entry_id, in db.query(ImportedOperation.matched_entity_id)
                              .join(ImportBatch).filter(
                                  ImportBatch.user_id == user_id, ImportedOperation.status == "CONFIRMED",
                                  ImportedOperation.matched_entity_type == "journal_entry",
                                  ImportedOperation.matched_entity_id.in_(purchase_claims)))
    purchase_matches = [(ops[0], by_id[entry_id], False) for entry_id, ops in purchase_claims.items()
                        if len(ops) == 1 and entry_id not in used_entry_ids]
    matches.extend(purchase_matches)

    emirates_entries = {entry.id for _, entry, emirates in matches if emirates}
    if not request.preview:
        _confirm_links(db, user_id, matches)
    linked_emirates = (db.query(ImportedOperation.matched_entity_id).join(ImportBatch)
                       .filter(ImportBatch.user_id == user_id, ImportedOperation.status == "CONFIRMED",
                               ImportedOperation.matched_entity_type == "journal_entry",
                               ImportedOperation.matched_entity_id.in_(enbd_journal_ids))
                       .distinct().count()) if enbd_journal_ids else 0
    return {"pending": len(operations) if request.preview else pending.count(),
            "matched": len(matches), "linked": 0 if request.preview else len(matches),
            "emirates_sadad": sum(emirates for _, _, emirates in matches), "emirates_journals": len(emirates_entries),
            "emirates_linked_journals": linked_emirates, "emirates_total_journals": len(enbd_journal_ids),
            "emirates_purchases": sum(entry.id not in snb_purchase_ids for _, entry, _ in purchase_matches)}
