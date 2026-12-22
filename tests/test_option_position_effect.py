from decimal import Decimal

import pytest

from app.investing.enums.option_position_effect import (
    OptionPositionEffect,
    resolve_option_position_effect,
)
from app.investing.enums.trade_type import TradeType


@pytest.mark.parametrize(
    ("side", "position_before", "expected"),
    [
        (TradeType.BUY, Decimal("0"), OptionPositionEffect.BUY_TO_OPEN),
        (TradeType.BUY, Decimal("-1"), OptionPositionEffect.BUY_TO_CLOSE),
        (TradeType.SELL, Decimal("1"), OptionPositionEffect.SELL_TO_CLOSE),
        (TradeType.SELL, Decimal("0"), OptionPositionEffect.SELL_TO_OPEN),
    ],
)
def test_resolve_option_position_effect(side, position_before, expected):
    assert resolve_option_position_effect(side, position_before) == expected
