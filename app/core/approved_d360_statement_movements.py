"""Post independently matched October D360 statement movements once."""

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

from app.accounting.application.transfer_service import TransferService
from app.accounting.models import Account, JournalEntry, JournalLine
from app.accounting.schemas.expense import ExpenseRequest
from app.accounting.schemas.transfer import TransferRequest
from app.accounting.services.expense_service import ExpenseService
from app.core.approved_bank_queue_reconciliation import _bank, run_approved_queue
from app.core.models.user import User
from app.investing.models.investment_platform import InvestmentPlatform


_SAUDI = timezone(timedelta(hours=3))
_BANKS = {
    "6042": (4, "D360"), "8206": (21, "D360"),
    "0202": (10, "BSF"), "1001": (7, "Alinma"),
}
# Each internal movement appears with the same trace on both D360 statements.
# For Wadaie, the cashout/top-up also appears on page 21 of the platform statement.
_REVIEWED = {
    466: ("2026-10-02", "20000.00", "6042", "8206", "0466"),
    2838: ("2026-10-02", "20000.00", "6042", "8206", "2838"),
    4516: ("2026-10-02", "6500.00", "6042", "8206", "4516"),
    8525: ("2026-10-04", "50.00", "8206", "6042", "8525"),
    3525: ("2026-10-06", "20016.53", "Wadaie", "6042", "3525"),
    4529: ("2026-10-06", "20016.53", "6042", "8206", "4529"),
    3535: ("2026-10-08", "82.95", "8206", "6042", "3535"),
    4026: ("2026-10-08", "9.03", "8206", "6042", "4026"),
    1056: ("2026-10-09", "200.00", "8206", "0202", "1056"),
    2928: ("2026-10-11", "5000.00", "8206", "1001", "2928"),
    3533: ("2026-10-11", "12200.00", "8206", "0202", "3533"),
    4523: ("2026-10-11", "47908.83", "8206", "Wadaie", "4523"),
    8890: ("2026-10-15", "8.92", "8206", "Marafiq", "8890"),
}
_EXPECTED_JOURNALS = {
    "0466": 777, "2838": 778, "4516": 779, "8525": 781, "3525": 653, "4529": 780,
    "3535": 782, "4026": 783, "1056": 791, "2928": 793, "3533": 792, "4523": 794, "8890": 795,
}
_LABELS = {
    "6042": ("6042", "d360 current"), "8206": ("8206", "sanabil", "d360 savings", "سنابل"),
    "0202": ("0202", "fransi", "bsf", "الفرنسي"), "1001": ("1001", "alinma", "الإنماء"),
    "Wadaie": ("wadaie", "ودائع"), "Marafiq": ("marafiq", "مرافق"),
}


def _names_parties(description, source, target):
    caption = description.casefold()
    return (any(label in caption for label in _LABELS[source])
            and any(label in caption for label in _LABELS[target]))


def _reference(trace, payee):
    if payee == "Marafiq":
        return f"bank-expense:21:d360-statement:20261015:{trace}"
    return f"account-transfer:d360-oct-statement:{trace}"


def _move(db, _operation_id, instructions, _fingerprint):
    date_iso, value, source, target, trace = instructions
    owner = _bank(db, 2, "SNB", "7304")
    if owner is None:
        return "unverified_owner", None
    uid = owner.user_id
    db.query(User.id).filter(User.id == uid).with_for_update().one()
    bank_accounts = {
        label: _bank(db, _BANKS[label][0], _BANKS[label][1], label, uid)
        for label in (source, target) if label in _BANKS
    }
    if any(account is None for account in bank_accounts.values()):
        return "unverified_bank", None
    platform = None
    if "Wadaie" in (source, target):
        platform = (db.query(InvestmentPlatform)
                    .filter_by(user_id=uid, code="WADAIE", currency_code="SAR", is_active=True)
                    .with_for_update().one_or_none())
        if platform is None:
            return "unverified_wadaie_wallet", None

    reference = _reference(trace, target)
    start = datetime.combine(date.fromisoformat(date_iso), time.min, _SAUDI)
    amount = Decimal(value)
    journals = db.query(JournalEntry).filter(JournalEntry.user_id == uid)
    exact = journals.filter(JournalEntry.related_reference == reference).one_or_none()
    if exact:
        return "already_reviewed", exact.id

    # Other independently verified bank traces in this same batch are distinct
    # transactions. Unknown same-amount entries still block posting.
    other_references = {_reference(item[4], item[3]) for item in _REVIEWED.values() if item[4] != trace}
    lookup_codes = (1130, 1160, 1390) if target == "Wadaie" else (1120,)
    ledger_amount = JournalLine.credit if target == "Marafiq" else JournalLine.debit
    nearby = (journals.join(JournalLine, JournalLine.journal_entry_id == JournalEntry.id)
              .join(Account, Account.id == JournalLine.account_id)
              .filter(JournalEntry.transaction_date >= start - timedelta(days=1),
                      JournalEntry.transaction_date < start + timedelta(days=2),
                      ledger_amount == amount, Account.code.in_(lookup_codes)).all())
    candidates = [entry for entry in nearby if entry.related_reference not in other_references]
    matching = [entry for entry in candidates
                if (entry.id == _EXPECTED_JOURNALS[trace] or f"ref {trace}" in entry.description.casefold())
                and _names_parties(entry.description, source, target)
                and ((entry.related_reference or "").startswith("account-transfer:") if target != "Marafiq"
                     else (entry.related_reference or "").startswith("bank-expense:"))]
    if len(matching) == 1:
        return "matched_existing", matching[0].id
    # A Wadaie withdrawal on 6 October credited 6042 before the separate sweep
    # from 6042 to 8206. Accept an explicit Wadaie -> 6042 journal as a separate leg.
    if trace == "4529":
        candidates = [entry for entry in candidates if not (
            ("wadaie" in entry.description.casefold() or "ودائع" in entry.description)
            and "6042" in entry.description and "8206" not in entry.description
            and (entry.related_reference or "").startswith("account-transfer:")
        )]
    if candidates:
        return "possible_duplicate", [entry.id for entry in candidates]

    if target == "Marafiq":
        entry = ExpenseService(db, uid).execute(ExpenseRequest(
            expense_account_code=5200, payment_bank_account_id=bank_accounts[source].id,
            amount=amount, transaction_date=start,
            description="Marafiq · utilities SADAD payment from D360 8206 · statement ref 8890",
        ))
    else:
        entry = TransferService(db, uid).execute(TransferRequest(
            from_account_code=1130 if source == "Wadaie" else 1120,
            to_account_code=1130 if target == "Wadaie" else 1120,
            from_bank_account_id=bank_accounts[source].id if source in bank_accounts else None,
            to_bank_account_id=bank_accounts[target].id if target in bank_accounts else None,
            from_investment_platform_id=platform.id if source == "Wadaie" else None,
            to_investment_platform_id=platform.id if target == "Wadaie" else None,
            amount=amount, transaction_date=start,
            description=f"{source} to {target} · D360 statement ref {trace}",
        ), auto_commit=False)
    entry.related_reference = reference
    db.commit()
    return "posted", entry.id


def reconcile_approved_d360_statement_movements(engine):
    return run_approved_queue(engine, {key: (value, None) for key, value in _REVIEWED.items()}, _move)
