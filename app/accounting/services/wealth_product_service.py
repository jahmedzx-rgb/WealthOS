from decimal import Decimal

from sqlalchemy.orm import Session

from app.accounting.models import Account, AlternativeInvestment, BankAccount, JournalEntry, JournalLine, SavingCircle
from app.accounting.schemas.wealth_products import AlternativeInvestmentRequest, AlternativeInvestmentReinvestedReturnRequest, SavingCircleRequest
from app.core.balance_policy import has_insufficient_balance


class WealthProductService:
    def __init__(self, db: Session, user_id: int):
        self.db = db
        self.user_id = user_id

    def _bank(self, bank_id: int, amount: Decimal, currency_code: str = "SAR") -> BankAccount:
        bank = self.db.query(BankAccount).filter(BankAccount.id == bank_id, BankAccount.user_id == self.user_id).first()
        if bank is None:
            raise ValueError("Funding bank account was not found.")
        if bank.currency_code != currency_code:
            raise ValueError("The bank account and investment currencies must match.")
        if has_insufficient_balance(bank.current_balance, amount):
            raise ValueError("The selected bank account does not have sufficient funds.")
        return bank

    def _post(self, bank: BankAccount, asset_code: int, amount: Decimal, description: str, transaction_date, reference: str):
        asset = self.db.query(Account).filter(Account.code == asset_code).one()
        cash = self.db.query(Account).filter(Account.code == 1120).one()
        entry = JournalEntry(user_id=self.user_id, description=description, transaction_date=transaction_date, related_reference=reference)
        self.db.add(entry); self.db.flush()
        self.db.add_all([
            JournalLine(journal_entry_id=entry.id, account_id=asset.id, debit=amount, credit=0),
            JournalLine(journal_entry_id=entry.id, account_id=cash.id, debit=0, credit=amount),
        ])
        bank.current_balance -= amount

    def create_saving_circle(self, request: SavingCircleRequest) -> SavingCircle:
        initial = request.installment_amount * request.installments_paid
        bank = self._bank(request.funding_bank_account_id, initial) if initial else self._bank(request.funding_bank_account_id, Decimal("0"))
        item = SavingCircle(user_id=self.user_id, **request.model_dump(exclude={"transaction_date"}))
        self.db.add(item); self.db.flush()
        if initial:
            self._post(bank, 1170, initial, f"Saving Circle · {item.circle_name} · {item.installments_paid} installments", request.transaction_date, f"saving-circle:{item.id}")
        self.db.commit(); self.db.refresh(item)
        return item

    def create_alternative(self, request: AlternativeInvestmentRequest) -> AlternativeInvestment:
        opening = request.recording_method == "OPENING"
        bank = None if opening else self._bank(request.funding_bank_account_id, request.principal_amount, request.currency_code.upper())
        data = request.model_dump(exclude={"transaction_date", "recording_method", "current_value"})
        data["currency_code"] = request.currency_code.upper()
        opening_value = request.current_value or request.principal_amount
        item = AlternativeInvestment(user_id=self.user_id, **data, current_value=opening_value)
        self.db.add(item); self.db.flush()
        asset_code = 1380 if request.investment_type in {"DEBT_CROWDFUNDING", "PRIVATE_FUND", "EQUITY_CROWDFUNDING", "REAL_ESTATE_CROWDFUNDING", "P2P_LENDING"} else 1390
        if opening:
            asset = self.db.query(Account).filter(Account.code == asset_code).one()
            equity = self.db.query(Account).filter(Account.code == 3150).one_or_none()
            if equity is None:
                raise ValueError("Opening balance equity is not configured.")
            entry = JournalEntry(user_id=self.user_id, description=f"Opening alternative investment · {item.investment_name} · {item.platform_name}", transaction_date=request.transaction_date, related_reference=f"alternative-investment:{item.id}")
            self.db.add(entry); self.db.flush()
            self.db.add_all([
                JournalLine(journal_entry_id=entry.id, account_id=asset.id, debit=opening_value, credit=0),
                JournalLine(journal_entry_id=entry.id, account_id=equity.id, debit=0, credit=opening_value),
            ])
        else:
            self._post(bank, asset_code, request.principal_amount, f"Alternative Investment · {item.investment_name} · {item.platform_name}", request.transaction_date, f"alternative-investment:{item.id}")
        self.db.commit(); self.db.refresh(item)
        return item

    def record_reinvested_return(
        self, investment_id: int, request: AlternativeInvestmentReinvestedReturnRequest,
    ) -> tuple[AlternativeInvestment, JournalEntry, bool]:
        item = self.db.query(AlternativeInvestment).filter(
            AlternativeInvestment.id == investment_id,
            AlternativeInvestment.user_id == self.user_id,
            AlternativeInvestment.status == "ACTIVE",
        ).with_for_update().first()
        if item is None:
            raise ValueError("Alternative investment was not found.")
        reference = f"alternative-investment:{item.id}:reinvested-return:{request.source_key}"
        existing = self.db.query(JournalEntry).filter(
            JournalEntry.user_id == self.user_id,
            JournalEntry.related_reference == reference,
        ).first()
        if existing is not None:
            return item, existing, False

        asset_code = 1380 if item.investment_type in {
            "DEBT_CROWDFUNDING", "PRIVATE_FUND", "EQUITY_CROWDFUNDING",
            "REAL_ESTATE_CROWDFUNDING", "P2P_LENDING",
        } else 1390
        asset = self.db.query(Account).filter(Account.code == asset_code).one()
        income = self.db.query(Account).filter(Account.code == 4300).one()
        entry = JournalEntry(
            user_id=self.user_id,
            description=f"Reinvested return · {item.investment_name} · {item.platform_name}",
            transaction_date=request.transaction_date,
            related_reference=reference,
        )
        self.db.add(entry); self.db.flush()
        self.db.add_all([
            JournalLine(journal_entry_id=entry.id, account_id=asset.id, debit=request.amount, credit=0),
            JournalLine(journal_entry_id=entry.id, account_id=income.id, debit=0, credit=request.amount),
        ])
        item.current_value += request.amount
        if request.note:
            marker = f"Reinvested return {request.transaction_date.date().isoformat()}: SAR {request.amount} · {request.note.strip()}"
            item.notes = f"{item.notes}\n{marker}".strip() if item.notes else marker
        self.db.commit(); self.db.refresh(item); self.db.refresh(entry)
        return item, entry, True
