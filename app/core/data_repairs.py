import re
from decimal import Decimal

from sqlalchemy.orm import Session

from app.accounting.models.bank_account import BankAccount
from app.accounting.models.journal_entry import JournalEntry, JournalEntryDescriptionAudit
from app.accounting.models.journal_line import JournalLine
from app.core.models.entity import Entity
from app.document_imports.models import ImportedOperation
from app.investing.models.broker import Broker
from app.investing.models.portfolio import Portfolio


_SNB_CAPITAL_TRANSFER_DESCRIPTION = (
    "SNB-Capital · تم تحويل مبلغ 100.00 ر.س من الحساب الجاري (305**964) الى الحساب "
    "الاستثماري 84700626072802 بتاريخ 10:41:57 2026-11-05. مجموع الرصيد الاستثماري "
    "المتاح هو 101.37 ر.س رمز العملية 20261105003252"
)
_TRANSFER_AMOUNT = Decimal("100.00")


def _last_four(value: str | None) -> str:
    digits = re.sub(r"\D", "", value or "")
    return digits[-4:]


def repair_duplicate_snb_capital_transfer(db: Session) -> bool:
    """Remove the one known double-post and reverse its duplicated balance impact.

    Every identifying fact is checked before mutation. Once repaired, the duplicate
    count is no longer two, so subsequent service starts are no-ops.
    """
    entries = (
        db.query(JournalEntry)
        .filter(
            JournalEntry.related_reference == "account-transfer:1120:1130",
            JournalEntry.description == _SNB_CAPITAL_TRANSFER_DESCRIPTION,
        )
        .order_by(JournalEntry.id)
        .all()
    )
    if len(entries) != 2:
        return False

    keep, duplicate = entries
    if keep.user_id != duplicate.user_id or keep.transaction_date != duplicate.transaction_date:
        return False

    def balanced_amount(entry_id: int) -> tuple[Decimal, Decimal, int]:
        lines = db.query(JournalLine).filter(JournalLine.journal_entry_id == entry_id).all()
        return (
            sum((Decimal(line.debit) for line in lines), Decimal("0")),
            sum((Decimal(line.credit) for line in lines), Decimal("0")),
            len(lines),
        )

    if balanced_amount(keep.id) != (_TRANSFER_AMOUNT, _TRANSFER_AMOUNT, 2):
        return False
    if balanced_amount(duplicate.id) != (_TRANSFER_AMOUNT, _TRANSFER_AMOUNT, 2):
        return False

    bank_candidates = [
        account
        for account in db.query(BankAccount).filter(
            BankAccount.user_id == keep.user_id,
            BankAccount.bank_name.ilike("%SNB%"),
        ).all()
        if _last_four(account.account_identifier_normalized or account.account_identifier) == "2305"
    ]
    portfolio_candidates = (
        db.query(Portfolio)
        .join(Entity, Entity.id == Portfolio.entity_id)
        .join(Broker, Broker.id == Portfolio.broker_id)
        .filter(
            Entity.user_id == keep.user_id,
            Portfolio.name == "Saudi Stocks",
            Broker.name == "AlAhli Tadawul",
        )
        .all()
    )
    if len(bank_candidates) != 1 or len(portfolio_candidates) != 1:
        return False

    bank = bank_candidates[0]
    portfolio = portfolio_candidates[0]
    if Decimal(portfolio.cash_balance) < _TRANSFER_AMOUNT:
        return False

    imported = (
        db.query(ImportedOperation)
        .filter(
            ImportedOperation.posting_reference.in_(
                (f"transfer:{keep.id}", f"transfer:{duplicate.id}")
            )
        )
        .all()
    )
    if len(imported) > 1:
        return False

    bank.current_balance = Decimal(bank.current_balance) + _TRANSFER_AMOUNT
    portfolio.cash_balance = Decimal(portfolio.cash_balance) - _TRANSFER_AMOUNT

    if imported:
        operation = imported[0]
        operation.posting_reference = f"transfer:{keep.id}"
        keep.related_reference = f"account-transfer:imported:{operation.id}"

    db.query(JournalEntryDescriptionAudit).filter(
        JournalEntryDescriptionAudit.journal_entry_id == duplicate.id
    ).delete(synchronize_session=False)
    db.query(JournalLine).filter(
        JournalLine.journal_entry_id == duplicate.id
    ).delete(synchronize_session=False)
    db.delete(duplicate)
    db.commit()
    return True
