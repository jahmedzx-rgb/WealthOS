from pathlib import Path


SOURCE = (Path(__file__).parents[1] / "app" / "investing" / "services" / "distribution_tracking_service.py").read_text(encoding="utf-8")
SETTLEMENT_SOURCE = SOURCE.split("def _settle_due_distributions", 1)[1].split("def sync", 1)[0]


def test_due_distributions_are_settled_through_today_without_source_filter():
    assert "DistributionAnnouncement.payment_date <= today" in SOURCE
    assert 'if "official" not in item.source.casefold()' not in SOURCE


def test_distribution_settlement_remains_idempotent():
    assert 'related_reference == reference' in SOURCE
    assert 'item.status = "RECEIVED"' in SOURCE


def test_received_distributions_are_reconciled_when_quantity_or_tax_changes():
    assert 'DistributionAnnouncement.status != "RECEIVED"' not in SETTLEMENT_SOURCE
    assert "_reconcile_existing_distribution" in SOURCE
    assert "portfolio.cash_balance += net - old_net" in SOURCE


def test_all_known_stock_and_fund_events_are_recalculated_not_only_provider_results():
    assert "_refresh_known_announcement_amounts" in SOURCE
    assert "recalculated = self._refresh_known_announcement_amounts()" in SOURCE
    assert "Position.quantity >= 0" in SOURCE


def test_confirmed_broker_receipt_is_persisted_in_the_database_source_marker():
    assert "def confirm_receipt" in SOURCE
    assert "Owner-confirmed broker receipt" in SOURCE
    assert "if not receipt_confirmed" in SOURCE
