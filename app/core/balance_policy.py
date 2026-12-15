from decimal import Decimal
import os

def historical_replay_allows_negative_balances() -> bool:
    """Whether temporary historical reconstruction may overdraw accounts."""
    return os.getenv("HISTORICAL_REPLAY_ALLOW_NEGATIVE_BALANCES", "false").strip().lower() in {
        "1", "true", "yes", "on",
    }


def has_insufficient_balance(available: Decimal, required: Decimal) -> bool:
    return not historical_replay_allows_negative_balances() and available < required


def exceeds_credit_limit(current_balance: Decimal, increase: Decimal, credit_limit: Decimal) -> bool:
    return (
        not historical_replay_allows_negative_balances()
        and current_balance + increase > credit_limit
    )
