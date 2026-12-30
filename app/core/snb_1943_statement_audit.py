"""One-time, read-only reconciliation of the supplied SNB statements."""

from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import re

from sqlalchemy import or_, text

from app.accounting.models import Account, BankAccount, JournalEntry, JournalLine
from app.accounting.models.credit_card_account import CreditCardAccount
from app.accounting.services.card_statement_service import SAUDI, aware
from app.document_imports.models import ImportBatch, ImportedOperation
from app.mobile_bridge.senders import sender_group


STATEMENT = (
    ('2026-01-03', '2026-01-05', '5000.00'),
    ('2026-01-06', '2026-01-06', '-4000.00'),
    ('2026-01-06', '2026-01-07', '77.30'),
    ('2026-01-06', '2026-01-08', '5000.00'),
    ('2026-01-07', '2026-01-10', '113.00'),
    ('2026-01-08', '2026-01-08', '250.00'),
    ('2026-01-12', '2026-01-12', '-14498.30'),
    ('2026-01-14', '2026-01-14', '14500.00'),
    ('2026-01-17', '2026-01-17', '-724.92'),
    ('2026-01-18', '2026-01-18', '724.92'),
    ('2026-02-15', '2026-02-15', '-14500.00'),
    ('2026-02-16', '2026-02-16', '4350.00'),
    ('2026-02-17', '2026-02-17', '-14500.00'),
    ('2026-02-17', '2026-02-19', '10000.00'),
    ('2026-02-17', '2026-02-19', '1000.00'),
    ('2026-02-17', '2026-02-19', '9000.00'),
    ('2026-02-18', '2026-02-18', '4650.00'),
    ('2026-03-02', '2026-03-02', '-6000.00'),
    ('2026-03-03', '2026-03-03', '-8500.00'),
    ('2026-03-03', '2026-03-04', '10000.00'),
    ('2026-03-04', '2026-03-04', '4500.00'),
    ('2026-03-12', '2026-03-12', '-500.00'),
    ('2026-03-12', '2026-03-12', '-9746.89'),
    ('2026-03-13', '2026-03-13', '500.00'),
    ('2026-03-13', '2026-03-13', '-5000.00'),
    ('2026-03-15', '2026-03-15', '14700.00'),
    ('2026-03-16', '2026-03-16', '46.89'),
    ('2026-04-14', '2026-04-14', '-4900.00'),
    ('2026-04-15', '2026-04-15', '50000.00'),
    ('2026-04-15', '2026-04-15', '24132.38'),
    ('2026-04-15', '2026-04-17', '10000.00'),
    ('2026-04-15', '2026-04-17', '5000.00'),
    ('2026-04-16', '2026-04-16', '-9600.00'),
    ('2026-04-17', '2026-04-17', '10867.62'),
    ('2026-05-19', '2026-05-19', '-9600.00'),
    ('2026-05-20', '2026-05-20', '4132.38'),
    ('2026-05-20', '2026-05-20', '-9500.00'),
    ('2026-05-20', '2026-05-20', '-4687.21'),
    ('2026-05-20', '2026-05-20', '-9000.00'),
    ('2026-05-20', '2026-05-20', '-9500.00'),
    ('2026-05-20', '2026-05-20', '-9000.00'),
    ('2026-05-20', '2026-05-20', '-445.17'),
    ('2026-05-21', '2026-05-21', '9600.00'),
    ('2026-05-21', '2026-05-21', '-367.22'),
    ('2026-05-21', '2026-05-21', '-42642.26'),
    ('2026-05-22', '2026-05-22', '64741.86'),
    ('2026-05-22', '2026-05-22', '16267.62'),
    ('2026-05-22', '2026-05-22', '-6000.00'),
    ('2026-06-03', '2026-06-03', '-5000.00'),
    ('2026-06-12', '2026-06-12', '-5000.00'),
    ('2026-06-12', '2026-06-12', '-9600.00'),
    ('2026-06-12', '2026-06-12', '-7300.00'),
    ('2026-06-12', '2026-06-12', '-5000.00'),
    ('2026-06-13', '2026-06-13', '5741.86'),
    ('2026-06-13', '2026-06-13', '25000.00'),
    ('2026-06-15', '2026-06-15', '-9600.00'),
    ('2026-06-15', '2026-06-15', '-5700.00'),
    ('2026-06-15', '2026-06-15', '-8000.00'),
    ('2026-06-15', '2026-06-15', '-4000.00'),
    ('2026-06-16', '2026-06-16', '-12500.00'),
    ('2026-06-16', '2026-06-16', '-22300.00'),
    ('2026-06-17', '2026-06-17', '24258.14'),
    ('2026-06-19', '2026-06-19', '40000.00'),
    ('2026-06-20', '2026-06-20', '5000.00'),
    ('2026-07-12', '2026-07-12', '-9600.00'),
    ('2026-07-13', '2026-07-13', '-5000.00'),
    ('2026-07-14', '2026-07-14', '150.61'),
    ('2026-07-14', '2026-07-14', '9600.00'),
    ('2026-07-14', '2026-07-14', '4849.39'),
    ('2026-07-14', '2026-07-14', '-10450.00'),
    ('2026-07-15', '2026-07-15', '10450.00'),
    ('2026-07-15', '2026-07-15', '-13400.00'),
    ('2026-07-15', '2026-07-15', '-13400.00'),
    ('2026-07-16', '2026-07-16', '13400.00'),
    ('2026-07-16', '2026-07-16', '13400.00'),
    ('2026-07-16', '2026-07-16', '-4000.00'),
    ('2026-07-16', '2026-07-16', '-15000.00'),
    ('2026-07-16', '2026-07-16', '-14400.00'),
    ('2026-07-17', '2026-07-17', '30000.00'),
    ('2026-07-17', '2026-07-17', '50.00'),
    ('2026-07-17', '2026-07-17', '3049.39'),
    ('2026-07-18', '2026-07-18', '-2148.24'),
    ('2026-07-18', '2026-07-18', '-12500.00'),
    ('2026-07-18', '2026-07-18', '-101.76'),
    ('2026-07-19', '2026-07-19', '15050.61'),
)


def audit_snb_1943_statement(db):
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SET TRANSACTION READ ONLY"))
        db.execute(text("SET LOCAL statement_timeout = '8s'"))
    owner = (db.query(BankAccount.user_id)
             .filter(BankAccount.id == 2, BankAccount.bank_name.ilike("SNB"),
                     BankAccount.account_identifier.endswith("7304"), BankAccount.currency_code == "SAR").one_or_none())
    if owner is None:
        return {"status": "owner_unverified"}
    card = db.query(CreditCardAccount).filter_by(user_id=owner.user_id, last4="1943", currency_code="SAR").one_or_none()
    if card is None or sender_group(card.issuer_bank) != "snb":
        return {"status": "card_unverified"}

    start = datetime.combine(date(2025, 12, 30), time.min, SAUDI)
    stop = datetime.combine(date(2026, 8, 5), time.min, SAUDI)
    entries = defaultdict(list)
    rows = (db.query(JournalEntry, JournalLine)
            .join(JournalLine, JournalLine.journal_entry_id == JournalEntry.id)
            .join(Account, Account.id == JournalLine.account_id)
            .filter(JournalEntry.user_id == owner.user_id, Account.code == 2110,
                    JournalEntry.transaction_date >= start, JournalEntry.transaction_date < stop))
    for entry, line in rows:
        entries[(entry.id, aware(entry.transaction_date).astimezone(SAUDI).date(), entry.related_reference or "")].append(line)

    journal = defaultdict(list)
    for (entry_id, day, reference), lines in entries.items():
        parts = reference.split(":")
        if len(parts) == 3 and parts[0] == "credit-card-sadad" and all(part.isdigit() for part in parts[1:]):
            if str(card.id) not in parts[1:]:
                continue
            value = max(max(line.credit, line.debit) for line in lines)
            value *= 1 if parts[1] == str(card.id) else -1
        elif len(parts) >= 2 and parts[0].startswith("credit-card") and parts[1] == str(card.id):
            value = sum(line.credit - line.debit for line in lines)
        else:
            continue
        journal[value].append((entry_id, day))

    drafts = defaultdict(list)
    draft_rows = (db.query(ImportedOperation.id, ImportedOperation.transaction_date, ImportedOperation.amount,
                           ImportedOperation.status, ImportedOperation.matched_entity_id, ImportedOperation.card_last4)
                  .join(ImportBatch)
                  .filter(ImportBatch.user_id == owner.user_id, ImportBatch.status != "REMOVED",
                          ImportedOperation.currency == "SAR",
                          ImportedOperation.operation_type.in_(["Expense", "Transfer", "Card payment", "Income"]),
                          ImportedOperation.transaction_date >= "2025-12-30",
                          ImportedOperation.transaction_date < "2026-08-05",
                          or_(ImportedOperation.card_last4 == "1943", ImportedOperation.description.contains("1943"))))
    for draft_id, stamp, amount, status, entry_id, last4 in draft_rows:
        try:
            day = aware(datetime.fromisoformat(stamp)).astimezone(SAUDI).date()
        except (TypeError, ValueError):
            continue
        drafts[amount].append((draft_id, day, status, entry_id, last4 == "1943"))

    by_item = {}
    exact_counts = Counter()
    for index, (date_text, posting_text, amount) in enumerate(STATEMENT, 1):
        day, posting, value = date.fromisoformat(date_text), date.fromisoformat(posting_text), Decimal(amount)
        exact = [entry_id for entry_id, entry_day in journal[value] if entry_day == day]
        nearby = [entry_id for entry_id, entry_day in journal[value] if entry_day != day and day - timedelta(days=1) <= entry_day <= posting + timedelta(days=1)]
        exact_counts.update(exact)
        queue = [(draft_id, status, entry_id, exact_card) for draft_id, draft_day, status, entry_id, exact_card in drafts[abs(value)]
                 if day - timedelta(days=1) <= draft_day <= posting + timedelta(days=1)]
        by_item[index] = [exact, nearby, queue]
    for result in by_item.values():
        result.append(all(exact_counts[entry_id] == 1 for entry_id in result[0]))

    purchase_rows = (db.query(JournalEntry.id, Account.code, JournalLine.debit, JournalLine.credit)
                     .join(JournalLine, JournalLine.journal_entry_id == JournalEntry.id)
                     .join(Account, Account.id == JournalLine.account_id)
                     .filter(JournalEntry.user_id == owner.user_id, JournalEntry.id.in_([1191, 1192, 1193, 1194])))
    purchase_liability = {entry_id: str(credit - debit) for entry_id, code, debit, credit in purchase_rows if code == 2110}
    d360_candidates = (db.query(JournalEntry.id)
                       .join(JournalLine, JournalLine.journal_entry_id == JournalEntry.id)
                       .join(Account, Account.id == JournalLine.account_id)
                       .filter(JournalEntry.user_id == owner.user_id, Account.code == 1120,
                               JournalLine.debit == Decimal("5000.00"),
                               JournalEntry.transaction_date >= datetime(2026, 1, 2, tzinfo=SAUDI),
                               JournalEntry.transaction_date < datetime(2026, 1, 5, tzinfo=SAUDI)))
    return {"items": by_item, "jan_settlement_liability": purchase_liability,
            "possible_d360_journals": [entry_id for entry_id, in d360_candidates]}
