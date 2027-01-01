from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, Field, model_validator


class CardPaymentRequest(BaseModel):
    credit_card_id: int = Field(..., gt=0)
    bank_account_id: int | None = Field(default=None, gt=0)
    payment_credit_card_id: int | None = Field(default=None, gt=0)

    credit_card_account_code: int = Field(
        ...,
        gt=0,
    )

    payment_account_code: int = Field(
        ...,
        gt=0,
    )

    amount: Decimal = Field(
        ...,
        gt=0,
    )

    transaction_date: datetime
    record_in_history: bool = False
    source_included_in_statement_on: date | None = None
    target_included_in_statement_on: date | None = None
    separate_payment_journal_id: int | None = Field(default=None, gt=0)

    description: str = Field(
        default="Credit Card Payment",
        max_length=255,
    )

    @model_validator(mode="after")
    def validate_payment_source(self):
        if (self.bank_account_id is None) == (self.payment_credit_card_id is None):
            raise ValueError("Select exactly one payment source.")
        if self.payment_credit_card_id == self.credit_card_id:
            raise ValueError("A credit card cannot pay itself.")
        if self.separate_payment_journal_id and not (self.record_in_history and self.source_included_in_statement_on and self.target_included_in_statement_on):
            raise ValueError("A separate same-amount payment requires both issued statement dates.")
        if self.record_in_history or self.source_included_in_statement_on or self.target_included_in_statement_on:
            if self.payment_credit_card_id is None:
                raise ValueError("Statement reconciliation requires two credit cards.")
            if self.amount != self.amount.quantize(Decimal("0.01")):
                raise ValueError("Use an amount with at most two decimal places.")
        return self
