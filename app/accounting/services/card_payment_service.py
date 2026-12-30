from datetime import UTC, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.accounting.schemas.card_payment import (
    CardPaymentRequest,
)
from app.accounting.services.account_resolver import (
    AccountResolver,
)
from app.accounting.services.funds_transfer_service import (
    FundsTransferService,
)
from app.accounting.models.credit_card_account import CreditCardAccount
from app.accounting.models.bank_account import BankAccount
from app.accounting.models import JournalEntry, JournalLine
from app.accounting.schemas.journal import JournalLineInput
from app.accounting.services.card_statement_service import SAUDI, aware, validate_card_date, statement_view
from app.core.balance_policy import exceeds_credit_limit, has_insufficient_balance


class CardPaymentService:
    def __init__(self, db: Session, user_id: int = 1):
        self.db = db
        self.user_id = user_id
        self.account_resolver = AccountResolver(db)
        self.funds_transfer_service = (
            FundsTransferService(db, user_id)
        )

    def _execute_in_statement_history(self, request: CardPaymentRequest):
        assert request.payment_credit_card_id is not None
        stamp = aware(request.transaction_date)
        now = datetime.now(UTC)
        if stamp > now:
            raise ValueError("Future card transactions cannot be posted before they occur.")
        transaction_day = stamp.astimezone(SAUDI).date()
        cards = {
            card.id: card for card in self.db.query(CreditCardAccount)
            .filter(CreditCardAccount.user_id == self.user_id,
                    CreditCardAccount.id.in_([request.credit_card_id, request.payment_credit_card_id]))
            .order_by(CreditCardAccount.id).with_for_update()
        }
        source = cards.get(request.payment_credit_card_id)
        target = cards.get(request.credit_card_id)
        if source is None or target is None:
            raise ValueError("The selected card was not found.")
        if source.currency_code != target.currency_code:
            raise ValueError("The card currencies must match.")
        requested_checkpoints = (
            (source, request.source_included_in_statement_on, request.amount),
            (target, request.target_included_in_statement_on, -request.amount),
        )
        checkpoints = []
        for card, date, effect in requested_checkpoints:
            if date is None:
                if not card.is_active:
                    raise ValueError("A closed card requires a statement date for historical reconciliation.")
                validate_card_date(card, stamp)
                continue
            checkpoint = datetime.combine(date, time(23, 59, 59), SAUDI)
            if date < transaction_day or checkpoint > now:
                raise ValueError("Use an issued statement dated on or after the payment.")
            checkpoints.append((card, checkpoint, effect))

        liability = self.account_resolver.get_by_code(2110)
        equity = self.account_resolver.get_by_code(3150)
        first = datetime.combine(transaction_day - timedelta(days=1), time.min, SAUDI)
        last = datetime.combine(transaction_day + timedelta(days=2), time.min, SAUDI)
        duplicate = (self.db.query(JournalEntry.id).join(JournalLine)
                     .filter(JournalEntry.user_id == self.user_id, JournalEntry.transaction_date >= first,
                             JournalEntry.transaction_date < last, JournalLine.account_id == liability.id,
                             JournalLine.credit == request.amount, or_(
                                 JournalEntry.related_reference.startswith(f"credit-card-sadad:{source.id}:"),
                                 JournalEntry.related_reference.like(f"credit-card-sadad:%:{target.id}"),
                             )).first())
        if duplicate:
            raise ValueError("A matching card payment is already in the ledger. Check the existing entry.")

        target_statement = (
            statement_view(self.db, target)["statement_balance"]
            if request.target_included_in_statement_on is None else None
        )
        entry = self.funds_transfer_service.execute(
            from_account_id=liability.id, to_account_id=liability.id, amount=request.amount,
            description=request.description, transaction_date=stamp,
            related_reference=f"credit-card-sadad:{source.id}:{target.id}", auto_commit=False,
        )
        ledger = self.funds_transfer_service.ledger
        for card, checkpoint, effect in checkpoints:
            debit, credit = max(effect, Decimal("0")), max(-effect, Decimal("0"))
            ledger.post(
                user_id=self.user_id, transaction_date=checkpoint,
                related_reference=f"opening-credit-card:{card.id}:statement-history-entry:{entry.id}",
                description=f"Statement reconciliation · •• {card.last4} · JE-{entry.id}",
                lines=[JournalLineInput(account_id=liability.id, debit=debit, credit=credit),
                       JournalLineInput(account_id=equity.id, debit=credit, credit=debit)],
            )
        if request.source_included_in_statement_on is None:
            source.current_balance += request.amount
        if target_statement is not None:
            target.current_balance -= request.amount
            target.statement_balance = max(target_statement - request.amount, Decimal("0"))
        self.db.commit()
        self.db.refresh(entry)
        return entry

    def execute(
        self,
        request: CardPaymentRequest,
    ):
        if request.source_included_in_statement_on or request.target_included_in_statement_on:
            return self._execute_in_statement_history(request)
        card = self.db.query(CreditCardAccount).filter(
            CreditCardAccount.id == request.credit_card_id,
            CreditCardAccount.user_id == self.user_id,
            CreditCardAccount.is_active.is_(True),
        ).with_for_update().first()
        if card is None:
            raise ValueError("لم يتم العثور على البطاقة الائتمانية.")
        validate_card_date(card, request.transaction_date)
        outstanding_statement = statement_view(self.db, card)['statement_balance']
        bank = None
        source_card = None
        source_statement = None
        if request.bank_account_id is not None:
            bank = self.db.query(BankAccount).filter(
                BankAccount.id == request.bank_account_id,
                BankAccount.user_id == self.user_id,
            ).first()
            if bank is None:
                raise ValueError("The selected bank account was not found.")
            if has_insufficient_balance(bank.current_balance, request.amount):
                raise ValueError("The payment exceeds the selected bank account balance.")
        else:
            if request.payment_credit_card_id == request.credit_card_id:
                raise ValueError("The payment card must be different from the card being paid.")
            source_card = self.db.query(CreditCardAccount).filter(
                CreditCardAccount.id == request.payment_credit_card_id,
                CreditCardAccount.user_id == self.user_id,
                CreditCardAccount.is_active.is_(True),
            ).with_for_update().first()
            if source_card is None:
                raise ValueError("The selected payment card was not found.")
            validate_card_date(source_card, request.transaction_date)
            if exceeds_credit_limit(source_card.current_balance, request.amount, source_card.credit_limit):
                raise ValueError("The SADAD payment exceeds the source card's available credit.")
            source_statement = statement_view(self.db, source_card)['statement_balance']
        payment_account = self.account_resolver.get_by_code(2110 if source_card is not None else request.payment_account_code)

        credit_card_account = (
            self.account_resolver.get_by_code(
                request.credit_card_account_code,
            )
        )

        entry = self.funds_transfer_service.execute(
            from_account_id=payment_account.id,
            to_account_id=credit_card_account.id,
            amount=request.amount,
            description=request.description,
            transaction_date=request.transaction_date,
            related_reference=(f"credit-card-sadad:{source_card.id}:{card.id}" if source_card is not None else f"credit-card-payment:{card.id}"),
            auto_commit=False,
        )
        card.current_balance -= request.amount
        card.statement_balance = max(outstanding_statement - request.amount, 0)
        if bank is not None:
            bank.current_balance -= request.amount
        if source_card is not None:
            source_card.current_balance += request.amount
            # Funding another card is new spending on the source card. It raises
            # current debt, but must not be added to an already-issued statement.
            source_card.statement_balance = source_statement
        self.db.commit()
        self.db.refresh(entry)
        return entry
