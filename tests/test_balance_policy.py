from datetime import UTC, datetime

from app.core.balance_policy import historical_replay_allows_negative_balances


def test_hosted_replay_defaults_on_until_explicitly_disabled(monkeypatch):
    monkeypatch.delenv("HISTORICAL_REPLAY_ALLOW_NEGATIVE_BALANCES", raising=False)
    monkeypatch.setenv("WEB_MODE", "true")
    assert historical_replay_allows_negative_balances(now=datetime(2026, 12, 15, tzinfo=UTC)) is True

    monkeypatch.setenv("HISTORICAL_REPLAY_ALLOW_NEGATIVE_BALANCES", "false")
    assert historical_replay_allows_negative_balances(now=datetime(2026, 12, 15, tzinfo=UTC)) is False


def test_local_mode_keeps_strict_balance_checks(monkeypatch):
    monkeypatch.delenv("HISTORICAL_REPLAY_ALLOW_NEGATIVE_BALANCES", raising=False)
    monkeypatch.setenv("WEB_MODE", "false")
    assert historical_replay_allows_negative_balances(now=datetime(2026, 12, 15, tzinfo=UTC)) is False


def test_hosted_replay_expires_automatically(monkeypatch):
    monkeypatch.delenv("HISTORICAL_REPLAY_ALLOW_NEGATIVE_BALANCES", raising=False)
    monkeypatch.delenv("HISTORICAL_REPLAY_NEGATIVE_BALANCES_EXPIRES_AT", raising=False)
    monkeypatch.setenv("WEB_MODE", "true")
    assert historical_replay_allows_negative_balances(now=datetime(2027, 2, 1, tzinfo=UTC)) is False
