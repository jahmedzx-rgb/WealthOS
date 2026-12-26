from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, Field


class TransferRequest(BaseModel):
    from_account_code: int = Field(..., gt=0)

    to_account_code: int = Field(..., gt=0)

    from_bank_account_id: int | None = Field(default=None, gt=0)
    closed_source_last4: str | None = Field(default=None, pattern=r"^[0-9]{4}$")
    closed_destination_last4: str | None = Field(default=None, pattern=r"^[0-9]{4}$")
    statement_reference: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{2,63}$")

    to_bank_account_id: int | None = Field(default=None, gt=0)

    from_investment_platform_id: int | None = Field(default=None, gt=0)

    to_investment_platform_id: int | None = Field(default=None, gt=0)

    from_portfolio_id: int | None = Field(default=None, gt=0)

    to_portfolio_id: int | None = Field(default=None, gt=0)

    imported_operation_id: int | None = Field(default=None, gt=0)

    amount: Decimal = Field(..., gt=0)

    transaction_date: datetime

    description: str = Field(
        default="Transfer Funds",
        max_length=255,
    )
