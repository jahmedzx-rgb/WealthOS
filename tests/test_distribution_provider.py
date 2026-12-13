from datetime import date, timedelta
from decimal import Decimal

from app.investing.services.distribution_provider import (
    DistributionEvent,
    MultiSourceDistributionProvider,
    VerifiedSaudiExchangeDistributionProvider,
    VerifiedFundDistributionProvider,
    infer_distribution_frequency,
)


class EmptyProvider:
    def get_upcoming(self, symbol):
        return None


class ConfirmedProvider:
    def get_upcoming(self, symbol):
        return DistributionEvent(date.today() + timedelta(days=2), Decimal("0.55"), "Saudi Exchange via Test")


def test_multi_source_distribution_provider_falls_back_in_order():
    event, checked = MultiSourceDistributionProvider([EmptyProvider(), ConfirmedProvider()]).get_upcoming("7010.SR")
    assert event is not None
    assert event.amount_per_unit == Decimal("0.55")
    assert event.date_kind == "payment"
    assert checked == ["EmptyProvider", "ConfirmedProvider"]


def test_multi_source_distribution_provider_reports_all_checked_sources():
    event, checked = MultiSourceDistributionProvider([EmptyProvider(), EmptyProvider()]).get_upcoming("AAPL")
    assert event is None
    assert checked == ["EmptyProvider", "EmptyProvider"]


def test_verified_alkhabeer_distribution_matches_official_announcement():
    event = VerifiedSaudiExchangeDistributionProvider().get_upcoming("4348.SR")
    assert event is not None
    assert event.distribution_date == date(2026, 10, 21)
    assert event.eligibility_date == date(2026, 8, 11)
    assert event.amount_per_unit == Decimal("0.105")
    assert event.source == "Saudi Exchange official announcement"
    assert event.frequency == "QUARTERLY"


def test_verified_mulkia_reit_distribution_tracks_end_of_announced_payment_window():
    event = VerifiedSaudiExchangeDistributionProvider().get_upcoming("4336.SR")
    assert event is not None
    assert event.eligibility_date == date(2026, 11, 2)
    assert event.distribution_date == date(2026, 12, 17)
    assert event.amount_per_unit == Decimal("0.08")
    assert "35 business days" in event.source
    assert event.frequency == "QUARTERLY"


def test_verified_stc_distribution_matches_official_announcement():
    event = VerifiedSaudiExchangeDistributionProvider().get_upcoming("7010.SR")
    assert event is not None
    assert event.eligibility_date == date(2026, 11, 2)
    assert event.distribution_date == date(2026, 11, 19)
    assert event.amount_per_unit == Decimal("0.55")
    assert event.source == "Saudi Exchange official announcement"
    assert event.frequency == "QUARTERLY"


def test_verified_gpty_weekly_distribution_matches_official_schedule():
    event = VerifiedFundDistributionProvider().get_upcoming("GPTY")
    assert event is not None
    assert event.eligibility_date == date(2026, 12, 9)
    assert event.distribution_date == date(2026, 12, 10)
    assert event.amount_per_unit == Decimal("0.2195")
    assert "broker SMS confirmed" in event.source
    assert event.frequency == "WEEKLY"


def test_verified_fepi_weekly_distribution_matches_official_schedule():
    event = VerifiedFundDistributionProvider().get_upcoming("FEPI")
    assert event is not None
    assert event.eligibility_date == date(2026, 12, 9)
    assert event.distribution_date == date(2026, 12, 10)
    assert event.amount_per_unit == Decimal("0.1665")
    assert "broker SMS confirmed" in event.source
    assert event.frequency == "WEEKLY"


def test_verified_fund_provider_returns_all_recent_official_events():
    provider = VerifiedFundDistributionProvider()
    assert [event.distribution_date for event in provider.get_recent("GPTY")] == [
        date(2026, 10, 29), date(2026, 11, 5), date(2026, 11, 13), date(2026, 11, 19), date(2026, 11, 27), date(2026, 12, 10)
    ]
    events, checked = MultiSourceDistributionProvider([provider]).get_events("FEPI")
    assert [event.amount_per_unit for event in events] == [
        Decimal("0.1964"), Decimal("0.1833"), Decimal("0.1798"), Decimal("0.1756"), Decimal("0.1705"), Decimal("0.1665")
    ]
    assert checked == ["VerifiedFund"]


def test_verified_gpiq_monthly_distribution_matches_broker_receipt():
    event = VerifiedFundDistributionProvider().get_upcoming("GPIQ")
    assert event is not None
    assert event.eligibility_date == date(2026, 12, 1)
    assert event.distribution_date == date(2026, 12, 7)
    assert event.amount_per_unit == Decimal("0.45089")
    assert event.frequency == "MONTHLY"
    assert "broker SMS confirmed" in event.source


def test_verified_qusa_and_iyri_distributions_match_official_schedules():
    provider = VerifiedFundDistributionProvider()
    qusa = provider.get_upcoming("QUSA")
    iyri = provider.get_upcoming("IYRI")
    assert (qusa.distribution_date, qusa.amount_per_unit) == (date(2026, 11, 24), Decimal("0.19025"))
    assert (iyri.distribution_date, iyri.amount_per_unit) == (date(2026, 11, 20), Decimal("0.4260"))


def test_distribution_frequency_is_inferred_from_actual_intervals():
    assert infer_distribution_frequency([date(2026, 1, 1), date(2026, 4, 2), date(2026, 7, 2)]) == "QUARTERLY"
    assert infer_distribution_frequency([date(2026, 1, 1), date(2026, 2, 1)]) == "MONTHLY"
    assert infer_distribution_frequency([date(2026, 1, 1)]) == "IRREGULAR"


def test_trailing_summary_returns_total_and_inferred_frequency(monkeypatch):
    from app.investing.services import distribution_provider

    today = date.today()
    events = {
        str(index): {"date": int(__import__("datetime").datetime.combine(event_date, __import__("datetime").time(), tzinfo=__import__("datetime").timezone.utc).timestamp()), "amount": 0.25}
        for index, event_date in enumerate([today - timedelta(days=270), today - timedelta(days=180), today - timedelta(days=90)])
    }
    monkeypatch.setattr(distribution_provider, "_load_json", lambda *args, **kwargs: {"chart": {"result": [{"events": {"dividends": events}}]}})
    total, frequency = distribution_provider.YahooDistributionProvider().get_trailing_year_summary("TEST")
    assert total == Decimal("0.75")
    assert frequency == "QUARTERLY"
