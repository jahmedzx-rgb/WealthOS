from sqlalchemy.orm import Session

from app.accounting.models.account import Account
from app.accounting.models.journal_entry import JournalEntry
from app.accounting.models.journal_line import JournalLine
from app.investing.models.investment_platform import InvestmentPlatform

from app.accounting.schemas.journal import (
    JournalLineInput,
)
from app.accounting.schemas.journal_entry import (
    JournalEntryRequest,
)
from app.accounting.services.account_resolver import (
    AccountResolver,
)
from app.accounting.services.ledger_service import (
    LedgerService,
)


class JournalEntryService:
    def __init__(self, db: Session, user_id: int = 1):
        self.db = db
        self.user_id = user_id
        self.ledger = LedgerService(db)
        self.account_resolver = AccountResolver(db)

    def execute(
        self,
        request: JournalEntryRequest,
    ):
        lines: list[JournalLineInput] = []

        for line in request.lines:
            account = (
                self.account_resolver.get_by_code(
                    line.account_code,
                )
            )

            lines.append(
                JournalLineInput(
                    account_id=account.id,
                    debit=line.debit,
                    credit=line.credit,
                )
            )

        entry = self.ledger.post(
            user_id=self.user_id,
            description=request.description,
            lines=lines,
            transaction_date=request.transaction_date,
            related_reference=request.related_reference,
        )
        self.db.commit()
        self.db.refresh(entry)
        return entry

    def correct_platform_principal_receipt(self, entry_id: int) -> JournalEntry:
        entry = (self.db.query(JournalEntry).filter_by(id=entry_id, user_id=self.user_id)
                 .with_for_update().one_or_none())
        if entry is None:
            raise ValueError("The original entry was not found.")
        kind, _, source = (entry.related_reference or "").partition(":")
        platform_code, _, source_id = source.partition(":")
        if kind != "deposit-income" or source_id != str(entry.id):
            raise ValueError("This entry is not a posted platform income receipt.")

        reference = f"accounting-reclassification:platform-principal:{entry.id}"
        existing = self.db.query(JournalEntry).filter_by(user_id=self.user_id, related_reference=reference).one_or_none()
        if existing is not None:
            return existing
        rows = (self.db.query(Account.code, JournalLine.debit, JournalLine.credit)
                .join(JournalLine, JournalLine.account_id == Account.id)
                .filter(JournalLine.journal_entry_id == entry.id).all())
        if len(rows) != 2:
            raise ValueError("The original receipt must contain only a bank credit and investment income.")
        balances = {code: debit - credit for code, debit, credit in rows}
        amount = balances.get(1120)
        if amount is None or amount <= 0 or balances.get(4300) != -amount:
            raise ValueError("The original bank and income amounts do not match.")

        platform = (self.db.query(InvestmentPlatform)
                    .filter_by(user_id=self.user_id, code=platform_code.upper(), is_active=True)
                    .with_for_update().one_or_none())
        if platform is None or platform.currency_code != "SAR" or platform.cash_balance < amount:
            raise ValueError("The referenced SAR platform must have sufficient cash for the correction.")
        correction = self.ledger.post(
            user_id=self.user_id,
            description=f"{platform.name} principal cashout correction · JE-{entry.id:04d}",
            related_reference=reference,
            lines=[JournalLineInput(account_id=self.account_resolver.get_by_code(4300).id, debit=amount),
                   JournalLineInput(account_id=self.account_resolver.get_brokerage_cash_account().id, credit=amount)],
        )
        platform.cash_balance -= amount
        self.db.commit()
        return correction
