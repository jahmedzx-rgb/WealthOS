from decimal import Decimal

from app.api.v1.portfolio import InKindRewardItem
from app.accounting.services.financial_summary_service import FinancialSummaryService


def test_explicit_reward_allocation_is_separate_from_market_quote():
    item = InKindRewardItem(
        security_id=1,
        quantity=Decimal("0.004921"),
        unit_cost=Decimal("338.47"),
        allocated_cost=Decimal("1.6666667"),
    )

    assert item.quantity * item.unit_cost != item.allocated_cost
    assert item.allocated_cost == Decimal("1.6666667")


def test_legacy_reward_payload_remains_supported():
    item = InKindRewardItem(
        security_id=1,
        quantity=Decimal("0.004921"),
        unit_cost=Decimal("338.47"),
    )

    assert item.allocated_cost is None


def test_original_reward_amount_is_read_from_reference_metadata():
    source = FinancialSummaryService._in_kind_reward_source(
        "in-kind-reward:7:op-123:source-SAR-25.00"
    )

    assert source == (Decimal("25.00"), "SAR")
