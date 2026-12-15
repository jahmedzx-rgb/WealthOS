from decimal import Decimal
from datetime import UTC, datetime
import os


DEFAULT_HOSTED_REPLAY_EXPIRY = datetime(2027, 1, 31, 23, 59, 59, tzinfo=UTC)


def _replay_expiry() -> datetime:
    raw = os.getenv("HISTORICAL_REPLAY_NEGATIVE_BALANCES_EXPIRES_AT", "").strip()
    if not raw:
        return DEFAULT_HOSTED_REPLAY_EXPIRY
    parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def historical_replay_allows_negative_balances(*, now: datetime | None = None) -> bool:
    """Whether bounded historical reconstruction may temporarily overdraw accounts."""
    configured = os.getenv(
        "HISTORICAL_REPLAY_ALLOW_NEGATIVE_BALANCES",
        os.getenv("WEB_MODE", "false"),
    )
    enabled = configured.strip().lower() in {
        "1", "true", "yes", "on",
    }
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    return enabled and current < _replay_expiry()


def has_insufficient_balance(available: Decimal, required: Decimal) -> bool:
    return not historical_replay_allows_negative_balances() and available < required


def exceeds_credit_limit(current_balance: Decimal, increase: Decimal, credit_limit: Decimal) -> bool:
    return (
        not historical_replay_allows_negative_balances()
        and current_balance + increase > credit_limit
    )
