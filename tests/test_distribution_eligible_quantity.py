from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace

from app.investing.services.distribution_tracking_service import DistributionTrackingService
from app.core.settings import settings


class FakeQuery:
    def __init__(self, trades):
        self.trades = trades

    def filter(self, *args):
        return self

    def all(self):
        return self.trades


class FakeSession:
    def __init__(self, trades):
        self.trades = trades

    def query(self, *args):
        return FakeQuery(self.trades)


def trade(side: str, quantity: str, trade_date: datetime):
    return SimpleNamespace(side=side, quantity=Decimal(quantity), trade_date=trade_date)


def test_opening_units_are_not_lost_when_reconstructing_record_date_quantity():
    later_trades = []
    assert DistributionTrackingService._quantity_before_later_trades(
        Decimal("3"), later_trades
    ) == Decimal("3")


def test_post_record_date_sale_is_reversed_to_reconstruct_eligible_units():
    later_sale = trade("SELL", "1", datetime(2026, 11, 19))
    assert DistributionTrackingService._quantity_before_later_trades(
        Decimal("2"), [later_sale]
    ) == Decimal("3")


def test_post_record_date_purchase_is_removed_from_eligible_units():
    later_purchase = trade("BUY", "2", datetime(2026, 11, 19))
    assert DistributionTrackingService._quantity_before_later_trades(
        Decimal("5"), [later_purchase]
    ) == Decimal("3")


def test_iyri_gross_tax_and_net_use_native_usd_before_sar_display_conversion():
    gross, tax, net = DistributionTrackingService._distribution_amounts(
        Decimal("3"), Decimal("0.4260"), Decimal("30"),
    )

    assert gross == Decimal("1.28")
    assert tax == Decimal("0.38")
    assert net == Decimal("0.90")
    assert net * Decimal("3.75") == Decimal("3.3750")


def test_private_confirmed_receipt_override_parser(monkeypatch):
    monkeypatch.setattr(settings, "DISTRIBUTION_RECEIPT_OVERRIDES", "33:3:1.28,bad,44:0:2")

    assert DistributionTrackingService._confirmed_receipts() == {
        33: (Decimal("3"), Decimal("1.28")),
    }
