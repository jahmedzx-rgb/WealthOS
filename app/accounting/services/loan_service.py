from __future__ import annotations

from datetime import UTC, date, datetime, time
from decimal import Decimal
import hashlib
import json
from math import ceil, log

from sqlalchemy.orm import Session

from app.accounting.models.loan import Loan, LoanPayment
from app.accounting.models.bank_account import BankAccount
from app.accounting.models.journal_entry import JournalEntry
from app.accounting.models.journal_line import JournalLine
from app.accounting.models.month_close import MonthClose
from app.accounting.schemas.journal import JournalLineInput
from app.accounting.schemas.loan import LoanRequest, LoanRefinanceRequest, LoanSettlementRequest, LoanUpdateRequest, LoanPaymentRequest, LoanStatementReconciliation
from app.accounting.services.account_resolver import AccountResolver
from app.accounting.services.ledger_service import LedgerService
from app.core.balance_policy import has_insufficient_balance
from app.core.models.user import User


class LoanService:
    LIABILITY_CODES = {"SHORT_TERM": 2140, "LONG_TERM": 2220, "MORTGAGE": 2210}

    def __init__(self, db: Session, user_id: int = 1):
        self.db = db
        self.accounts = AccountResolver(db)
        self.ledger = LedgerService(db)
        self.user_id = user_id

    def create(self, request: LoanRequest) -> Loan:
        liability_code = self.LIABILITY_CODES[request.loan_type]
        liability = self.accounts.get_by_code(liability_code)
        bank_record = None
        if request.destination_bank_account_id:
            bank_record = self.db.query(BankAccount).filter(BankAccount.id == request.destination_bank_account_id, BankAccount.user_id == self.user_id).first()
            if bank_record is None:
                raise ValueError("Select a valid destination bank account.")
        payment_bank_record = self.db.query(BankAccount).filter(BankAccount.id == request.payment_bank_account_id, BankAccount.user_id == self.user_id).first() if request.payment_bank_account_id else None
        if request.payment_bank_account_id and payment_bank_record is None:
            raise ValueError("Select a valid payment bank account.")
        if request.recording_method == "OPENING":
            opening_equity = self.accounts.get_by_code(3150)
            outstanding = request.current_outstanding_balance or (request.monthly_payment * request.remaining_installments + request.bank_balance_adjustment)
            lines = [
                JournalLineInput(account_id=opening_equity.id, debit=outstanding, credit=Decimal("0.00")),
                JournalLineInput(account_id=liability.id, debit=Decimal("0.00"), credit=outstanding),
            ]
            entry = self.ledger.post(
                description=f"Opening loan balance: {request.name}", lines=lines, user_id=self.user_id,
                transaction_date=datetime.combine(request.opening_balance_date, time(12), tzinfo=UTC),
                related_reference=f"loan-opening:{request.name}",
            )
            private_details = {
                "recording_method": "OPENING",
                "opening_balance_date": request.opening_balance_date.isoformat(),
                "remaining_installments": request.remaining_installments,
                "current_outstanding_balance": str(outstanding),
                "early_settlement_amount": str(request.early_settlement_amount) if request.early_settlement_amount is not None else None,
                "bank_balance_adjustment": str(request.bank_balance_adjustment),
                "payment_day": request.payment_day,
                "historical_receiving_bank_account_id": request.destination_bank_account_id,
                "payment_bank_account_id": request.payment_bank_account_id,
            }
        else:
            bank = self.accounts.get_by_code(request.destination_account_code)
            outstanding = request.principal_amount
            lines = [
                JournalLineInput(account_id=bank.id, debit=request.amount_received, credit=Decimal("0.00")),
                JournalLineInput(account_id=liability.id, debit=Decimal("0.00"), credit=request.principal_amount),
            ]
            if request.fees:
                fees = self.accounts.get_by_code(5790)
                lines.insert(1, JournalLineInput(account_id=fees.id, debit=request.fees, credit=Decimal("0.00")))
            entry = self.ledger.post(description=f"New loan: {request.name}", lines=lines, user_id=self.user_id, related_reference=f"loan-funding:bank-account:{bank_record.id}")
            private_details = {"recording_method": "BANK", "payment_day": request.payment_day, "payment_bank_account_id": request.payment_bank_account_id, "remaining_installments": request.term_months}
        loan = Loan(
            user_id=self.user_id, name=request.name, lender=request.lender, loan_type=request.loan_type,
            principal_amount=request.principal_amount, outstanding_balance=outstanding,
            amount_received=request.amount_received, fees=request.fees, annual_rate=request.annual_rate,
            term_months=request.term_months, monthly_payment=request.monthly_payment,
            first_payment_date=request.first_payment_date, destination_account_code=request.destination_account_code,
            destination_bank_account_id=request.destination_bank_account_id, liability_account_code=liability_code,
            journal_entry_id=entry.id, private_details=private_details,
        )
        self.db.add(loan)
        if request.recording_method == "BANK":
            bank_record.current_balance += request.amount_received
        self.db.commit()
        self.db.refresh(loan)
        return loan

    def list(self) -> list[Loan]:
        return self.db.query(Loan).filter(Loan.user_id == self.user_id).order_by(Loan.created_at.desc()).all()

    def get(self, loan_id: int) -> Loan:
        loan = self.db.query(Loan).filter(Loan.id == loan_id, Loan.user_id == self.user_id).first()
        if loan is None:
            raise ValueError("Loan not found.")
        return loan

    def update(self, loan_id: int, request: LoanUpdateRequest) -> Loan:
        loan = self.get(loan_id)
        if loan.loan_type == 'PRIVATE_FLEXIBLE':
            raise ValueError('Use the private loan workflow; scheduled-loan edits are not supported.')
        if loan.status != "ACTIVE":
            raise ValueError("Only active loans can be edited.")
        values = request.model_dump()
        payment_day = values.pop("payment_day", None) or request.first_payment_date.day
        payment_bank_account_id = values.pop("payment_bank_account_id", None) or loan.destination_bank_account_id
        if payment_bank_account_id is not None:
            bank_record = self.db.query(BankAccount).filter(BankAccount.id == payment_bank_account_id, BankAccount.user_id == self.user_id).first()
            if bank_record is None:
                raise ValueError("Select a valid payment bank account.")
        for field, value in values.items():
            setattr(loan, field, value)
        details = dict(loan.private_details or {})
        details["payment_day"] = payment_day
        details["payment_bank_account_id"] = payment_bank_account_id
        details["remaining_installments"] = self._remaining_installments(loan)
        loan.private_details = details
        self.db.commit(); self.db.refresh(loan)
        return loan

    def void(self, loan_id: int) -> Loan:
        loan = self.get(loan_id)
        if loan.loan_type == 'PRIVATE_FLEXIBLE':
            raise ValueError('Private loan cancellation requires an audited correction and is not available yet.')
        if loan.status != "ACTIVE":
            raise ValueError("Only active loans can be voided.")
        from app.accounting.models.journal_line import JournalLine
        original_lines = self.db.query(JournalLine).filter(JournalLine.journal_entry_id == loan.journal_entry_id).all()
        reversal = [JournalLineInput(account_id=line.account_id, debit=line.credit, credit=line.debit) for line in original_lines]
        self.ledger.post(description=f"Void loan: {loan.name}", lines=reversal, user_id=self.user_id)
        if loan.destination_bank_account_id is not None:
            bank_record = self.db.query(BankAccount).filter(BankAccount.id == loan.destination_bank_account_id, BankAccount.user_id == self.user_id).first()
            if bank_record is not None:
                bank_record.current_balance -= loan.amount_received
        loan.status = "VOID"; loan.outstanding_balance = Decimal("0.00")
        self.db.commit(); self.db.refresh(loan)
        return loan

    def settle(self, loan_id: int, request: LoanSettlementRequest) -> Loan:
        loan = self.get(loan_id)
        if loan.loan_type == 'PRIVATE_FLEXIBLE':
            raise ValueError('Use the private loan payment workflow.')
        if loan.status != "ACTIVE":
            raise ValueError("Only active loans can be settled.")
        liability = self.accounts.get_by_code(loan.liability_account_code)
        bank = self.accounts.get_by_code(request.payment_account_code)
        bank_record = self.db.query(BankAccount).filter(BankAccount.id == request.payment_bank_account_id, BankAccount.user_id == self.user_id).first()
        if bank_record is None:
            raise ValueError("Select a valid settlement bank account.")
        if has_insufficient_balance(bank_record.current_balance, request.settlement_amount):
            raise ValueError("The settlement bank account does not have sufficient funds.")
        outstanding = loan.outstanding_balance
        lines = [JournalLineInput(account_id=liability.id, debit=outstanding, credit=Decimal("0.00")), JournalLineInput(account_id=bank.id, debit=Decimal("0.00"), credit=request.settlement_amount)]
        difference = request.settlement_amount - outstanding
        if difference > 0:
            expense = self.accounts.get_by_code(5790); lines.append(JournalLineInput(account_id=expense.id, debit=difference, credit=Decimal("0.00")))
        elif difference < 0:
            income = self.accounts.get_by_code(4900); lines.append(JournalLineInput(account_id=income.id, debit=Decimal("0.00"), credit=-difference))
        self.ledger.post(description=f"Early settlement: {loan.name}", lines=lines, user_id=self.user_id, related_reference=f"loan-settlement:{loan.id}:bank-account:{bank_record.id}")
        bank_record.current_balance -= request.settlement_amount
        loan.status = "SETTLED"; loan.outstanding_balance = Decimal("0.00")
        self.db.commit(); self.db.refresh(loan)
        return loan

    def record_payment(self, loan_id: int, request: LoanPaymentRequest) -> LoanPayment:
        if not self.db.query(User).filter(User.id == self.user_id).with_for_update().first():
            raise ValueError("User not found.")
        fingerprint = hashlib.sha256(json.dumps(request.model_dump(mode="json"), sort_keys=True).encode()).hexdigest()
        replay = self.db.query(LoanPayment).filter_by(user_id=self.user_id, idempotency_key=request.idempotency_key).first()
        if replay:
            if replay.payload_hash != fingerprint or replay.loan_id != loan_id:
                raise ValueError("This payment request key was already used with different details.")
            return replay

        loan = self.get(loan_id)
        if loan.loan_type == "PRIVATE_FLEXIBLE":
            raise ValueError("Use the private-loan payment workflow.")
        if loan.status != "ACTIVE":
            raise ValueError("Only active loans can receive installment payments.")
        if loan.first_payment_date and request.payment_date < loan.first_payment_date:
            raise ValueError("Payment date cannot precede the first installment date.")
        bank_record = self.db.query(BankAccount).filter(
            BankAccount.id == request.payment_bank_account_id, BankAccount.user_id == self.user_id
        ).with_for_update().first()
        if bank_record is None or bank_record.currency_code != "SAR":
            raise ValueError("Select a valid SAR bank account.")
        if has_insufficient_balance(bank_record.current_balance, request.amount):
            raise ValueError("The selected bank account does not have sufficient funds.")

        details = dict(loan.private_details or {})
        recorded = self.db.query(LoanPayment).filter_by(user_id=self.user_id, loan_id=loan.id).order_by(LoanPayment.installment_number.desc()).first()
        remaining = int(details.get("remaining_installments") or self._remaining_installments(loan))
        installment_number = loan.term_months - remaining + 1
        if recorded:
            installment_number = max(installment_number, recorded.installment_number + 1)
            if request.payment_date <= recorded.payment_date:
                raise ValueError("Each installment must be recorded after the previous payment date.")
        if remaining <= 0:
            raise ValueError("This loan has no scheduled installments remaining.")

        interest_paid = (loan.outstanding_balance * loan.annual_rate / Decimal("1200")).quantize(Decimal("0.01"))
        principal_paid = request.amount - interest_paid
        if principal_paid <= 0:
            raise ValueError("This installment does not cover the estimated monthly interest.")
        if principal_paid > loan.outstanding_balance:
            raise ValueError("This amount exceeds the scheduled installment balance. Use Early settlement for a full payoff.")
        outstanding_after = loan.outstanding_balance - principal_paid
        if outstanding_after < Decimal("0.01"):
            principal_paid = loan.outstanding_balance
            interest_paid = request.amount - principal_paid
            outstanding_after = Decimal("0.00")
        loan.outstanding_balance = outstanding_after
        next_remaining = 0 if outstanding_after == 0 else self._remaining_installments(loan)

        liability = self.accounts.get_by_code(loan.liability_account_code)
        bank = self.accounts.get_by_code(1120)
        lines = [
            JournalLineInput(account_id=liability.id, debit=principal_paid, credit=Decimal("0.00")),
            JournalLineInput(account_id=bank.id, debit=Decimal("0.00"), credit=request.amount),
        ]
        if interest_paid:
            finance_cost = self.accounts.get_by_code(5790)
            lines.append(JournalLineInput(account_id=finance_cost.id, debit=interest_paid, credit=Decimal("0.00")))
        entry = self.ledger.post(
            description=f"Loan installment {installment_number}: {loan.name}", lines=lines, user_id=self.user_id,
            transaction_date=datetime.combine(request.payment_date, time(12), tzinfo=UTC),
            related_reference=f"loan-payment:{loan.id}:installment:{installment_number}:bank-account:{bank_record.id}",
        )
        details["remaining_installments"] = next_remaining
        details["current_outstanding_balance"] = str(outstanding_after)
        loan.private_details = details
        if outstanding_after == 0:
            loan.status = "SETTLED"
        bank_record.current_balance -= request.amount
        payment = LoanPayment(
            user_id=self.user_id, loan_id=loan.id, installment_number=installment_number,
            payment_date=request.payment_date, amount=request.amount, principal_paid=principal_paid,
            interest_paid=interest_paid, outstanding_after=outstanding_after,
            remaining_installments=next_remaining, bank_account_id=bank_record.id,
            journal_entry_id=entry.id, idempotency_key=request.idempotency_key,
            payload_hash=fingerprint, note=request.note.strip(),
        )
        self.db.add(payment)
        self.db.commit(); self.db.refresh(payment)
        return payment

    def payment_history(self, loan_id: int) -> list[LoanPayment]:
        loan = self.get(loan_id)
        if loan.loan_type == "PRIVATE_FLEXIBLE":
            raise ValueError("Use the private-loan payment history.")
        return self.db.query(LoanPayment).filter_by(user_id=self.user_id, loan_id=loan.id).order_by(LoanPayment.installment_number).all()

    def reconcile_statement(self, loan_id: int, request: LoanStatementReconciliation) -> dict:
        self.db.query(User).filter_by(id=self.user_id).with_for_update().one()
        loan = self.get(loan_id)
        details = dict(loan.private_details or {})
        if loan.status != "ACTIVE" or loan.loan_type == "PRIVATE_FLEXIBLE" or not details.get("opening_balance_date"):
            raise ValueError("An active scheduled loan with a recorded opening balance is required.")
        opening = date.fromisoformat(details["opening_balance_date"])
        payment = request.missing_payment
        if payment.payment_date < opening or payment.payment_date > date.today():
            raise ValueError("The missing payment must be on or after opening and already occurred.")
        bank_record = self.db.query(BankAccount).filter_by(id=request.payment_bank_account_id, user_id=self.user_id).with_for_update().first()
        if bank_record is None or bank_record.currency_code != "SAR":
            raise ValueError("Select a valid SAR bank account.")
        history = self.payment_history(loan.id)
        prior = {row["date"]: row for row in details.get("statement_prior_payments", [])}
        for item in request.prior_payments:
            day = item.payment_date.isoformat()
            if item.payment_date >= opening or any(row.payment_date == item.payment_date for row in history):
                raise ValueError("History-only details must precede the opening balance and have no posted payment.")
            if day in prior and (Decimal(prior[day]["amount"]) != item.amount or prior[day]["bank_last4"] != bank_record.account_identifier[-4:]):
                raise ValueError("A different history-only payment already uses that date.")
            prior.setdefault(day, {"date": day, "amount": str(item.amount), "bank_last4": bank_record.account_identifier[-4:], "source": request.source.strip()})
        details["statement_prior_payments"] = [prior[key] for key in sorted(prior)]
        existing = next((row for row in history if row.payment_date == payment.payment_date), None)
        if existing:
            if existing.amount != payment.amount or existing.bank_account_id != bank_record.id:
                raise ValueError("The date already has a different posted installment.")
            loan.private_details = details
            self.db.commit()
            return {"journal_entry_id": existing.journal_entry_id, "history_count": len(prior)}
        following = [row for row in history if row.payment_date > payment.payment_date]
        if not following or has_insufficient_balance(bank_record.current_balance, payment.amount):
            raise ValueError("An existing later installment and sufficient bank funds are required to fill a gap.")
        first = following[0]
        months = 12 * (first.payment_date.year - payment.payment_date.year) + first.payment_date.month - payment.payment_date.month
        number = first.installment_number - months
        previous_number = max((row.installment_number for row in history if row.payment_date < payment.payment_date), default=0)
        if months <= 0 or number <= previous_number:
            raise ValueError("The statement date does not fit an unused installment in the existing sequence.")
        if self.db.query(MonthClose.id).filter(
            MonthClose.user_id == self.user_id, MonthClose.status == "CLOSED",
            MonthClose.period_start <= following[-1].payment_date, MonthClose.period_end >= payment.payment_date,
        ).first():
            raise ValueError("The correction overlaps a closed accounting period.")
        if following[-1].outstanding_after != loan.outstanding_balance:
            raise ValueError("The loan balance differs from its last installment. Reconcile it before inserting an older payment.")

        liability = self.accounts.get_by_code(loan.liability_account_code)
        finance = self.accounts.get_by_code(5790)
        bank = self.accounts.get_by_code(1120)
        starting_balance = first.outstanding_after + first.principal_paid
        def split(amount, balance):
            interest = (balance * loan.annual_rate / Decimal("1200")).quantize(Decimal("0.01"))
            principal = amount - interest
            if not 0 < principal < balance:
                raise ValueError("The corrected installment would require a separate loan settlement review.")
            return principal, interest

        principal, interest = split(payment.amount, starting_balance)
        balance = starting_balance - principal
        plans = []
        for row in following:
            entry = self.db.query(JournalEntry).filter_by(id=row.journal_entry_id, user_id=self.user_id).one()
            lines = self.db.query(JournalLine).filter_by(journal_entry_id=entry.id).all()
            by_account = {line.account_id: line for line in lines}
            debt, fee, cash = (by_account.get(account.id) for account in (liability, finance, bank))
            if (len(lines) != (3 if row.interest_paid else 2) or debt is None or cash is None
                or debt.debit != row.principal_paid or cash.credit != row.amount
                or (fee.debit if fee else 0) != row.interest_paid):
                raise ValueError("An existing installment's journal does not match its recorded split.")
            updated_principal, updated_interest = split(row.amount, balance)
            if bool(updated_interest) != bool(fee):
                raise ValueError("The revised interest requires a separate ledger review.")
            balance -= updated_principal
            plans.append((row, debt, fee, updated_principal, updated_interest, balance))

        new_lines = [JournalLineInput(account_id=liability.id, debit=principal), JournalLineInput(account_id=bank.id, credit=payment.amount)]
        if interest:
            new_lines.append(JournalLineInput(account_id=finance.id, debit=interest))
        entry = self.ledger.post(description=f"Loan installment {number}: {loan.name}", lines=new_lines, user_id=self.user_id,
            transaction_date=datetime.combine(payment.payment_date, time(12), tzinfo=UTC),
            related_reference=f"loan-payment:{loan.id}:installment:{number}:bank-account:{bank_record.id}")
        loan.outstanding_balance = starting_balance - principal
        key = f"statement-reconcile:{loan.id}:{payment.payment_date}"
        self.db.add(LoanPayment(user_id=self.user_id, loan_id=loan.id, installment_number=number, payment_date=payment.payment_date,
            amount=payment.amount, principal_paid=principal, interest_paid=interest, outstanding_after=loan.outstanding_balance,
            remaining_installments=self._remaining_installments(loan), bank_account_id=bank_record.id, journal_entry_id=entry.id,
            idempotency_key=key, payload_hash=hashlib.sha256(key.encode()).hexdigest(), note=request.source.strip()))
        audit = []
        for row, debt, fee, updated_principal, updated_interest, balance in plans:
            audit.append({"journal_entry_id": row.journal_entry_id, "principal": str(row.principal_paid),
                "interest": str(row.interest_paid), "outstanding_after": str(row.outstanding_after)})
            debt.debit = row.principal_paid = updated_principal
            if fee is not None:
                fee.debit = updated_interest
            row.interest_paid = updated_interest
            loan.outstanding_balance = row.outstanding_after = balance
            row.remaining_installments = self._remaining_installments(loan)
        bank_record.current_balance -= payment.amount
        details["remaining_installments"] = self._remaining_installments(loan)
        details["current_outstanding_balance"] = str(loan.outstanding_balance)
        details["statement_reconciliation_audit"] = [*details.get("statement_reconciliation_audit", []),
            {"entry_id": entry.id, "source": request.source.strip(), "revised_installments": audit}]
        loan.private_details = details
        self.db.commit()
        return {"journal_entry_id": entry.id, "history_count": len(prior)}

    @staticmethod
    def _remaining_installments(loan: Loan) -> int:
        balance, payment = float(loan.outstanding_balance), float(loan.monthly_payment)
        if balance <= 0 or payment <= 0:
            return 0
        rate = float(loan.annual_rate) / 1200
        if rate == 0:
            return min(loan.term_months, ceil(balance / payment))
        ratio = rate * balance / payment
        if ratio >= 1:
            return loan.term_months
        return min(loan.term_months, ceil(-log(1 - ratio) / log(1 + rate)))

    def refinance(self, loan_id: int, request: LoanRefinanceRequest) -> Loan:
        old = self.get(loan_id)
        if old.loan_type == 'PRIVATE_FLEXIBLE':
            raise ValueError('Private loan refinancing is not supported.')
        if old.status != "ACTIVE":
            raise ValueError("Only active loans can be refinanced.")
        old_liability = self.accounts.get_by_code(old.liability_account_code)
        new_code = self.LIABILITY_CODES[request.loan_type]
        new_liability = self.accounts.get_by_code(new_code)
        bank = self.accounts.get_by_code(request.bank_account_code)
        bank_record = self.db.query(BankAccount).filter(BankAccount.id == request.bank_account_id, BankAccount.user_id == self.user_id).first()
        if bank_record is None:
            raise ValueError("Select a valid refinance bank account.")
        fees_account = self.accounts.get_by_code(5790)
        debits = old.outstanding_balance + request.fees
        lines = [JournalLineInput(account_id=old_liability.id, debit=old.outstanding_balance, credit=Decimal("0.00")), JournalLineInput(account_id=new_liability.id, debit=Decimal("0.00"), credit=request.principal_amount)]
        if request.fees:
            lines.append(JournalLineInput(account_id=fees_account.id, debit=request.fees, credit=Decimal("0.00")))
        difference = request.principal_amount - debits
        if difference > 0:
            lines.append(JournalLineInput(account_id=bank.id, debit=difference, credit=Decimal("0.00")))
        elif difference < 0:
            lines.append(JournalLineInput(account_id=bank.id, debit=Decimal("0.00"), credit=-difference))
        entry = self.ledger.post(description=f"Debt purchase: {old.name} to {request.lender}", lines=lines, user_id=self.user_id, related_reference=f"loan-refinance:{old.id}:bank-account:{bank_record.id}")
        bank_record.current_balance += difference
        old.status = "REFINANCED"; old.outstanding_balance = Decimal("0.00")
        new = Loan(user_id=self.user_id, name=f"{old.name} · Refinance", lender=request.lender, loan_type=request.loan_type, principal_amount=request.principal_amount, outstanding_balance=request.principal_amount, amount_received=request.principal_amount-request.fees, fees=request.fees, annual_rate=request.annual_rate, term_months=request.term_months, monthly_payment=request.monthly_payment, first_payment_date=request.first_payment_date, destination_account_code=request.bank_account_code, destination_bank_account_id=bank_record.id, liability_account_code=new_code, journal_entry_id=entry.id, status="ACTIVE")
        self.db.add(new); self.db.commit(); self.db.refresh(new)
        return new
