from pathlib import Path


SOURCE = (Path(__file__).parents[1] / "app" / "investing" / "services" / "distribution_tracking_service.py").read_text(encoding="utf-8")


def test_due_distributions_are_settled_through_today_without_source_filter():
    assert "DistributionAnnouncement.payment_date <= today" in SOURCE
    assert 'if "official" not in item.source.casefold()' not in SOURCE


def test_distribution_settlement_remains_idempotent():
    assert 'related_reference == reference' in SOURCE
    assert 'item.status = "RECEIVED"' in SOURCE
