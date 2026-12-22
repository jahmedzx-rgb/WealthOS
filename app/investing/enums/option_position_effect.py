from decimal import Decimal
from enum import Enum

from app.investing.enums.trade_type import TradeType


class OptionPositionEffect(str, Enum):
    BUY_TO_OPEN = "BUY_TO_OPEN"
    BUY_TO_CLOSE = "BUY_TO_CLOSE"
    SELL_TO_OPEN = "SELL_TO_OPEN"
    SELL_TO_CLOSE = "SELL_TO_CLOSE"


def resolve_option_position_effect(
    side: TradeType | str,
    position_quantity_before_trade: Decimal,
) -> OptionPositionEffect:
    """Describe what an option order does to the position that existed before it."""
    normalized_side = TradeType(side)
    if normalized_side == TradeType.BUY:
        return (
            OptionPositionEffect.BUY_TO_CLOSE
            if position_quantity_before_trade < 0
            else OptionPositionEffect.BUY_TO_OPEN
        )
    if normalized_side == TradeType.SELL:
        return (
            OptionPositionEffect.SELL_TO_CLOSE
            if position_quantity_before_trade > 0
            else OptionPositionEffect.SELL_TO_OPEN
        )
    raise ValueError(f"Unsupported option trade side: {side}")


def option_position_effect_label(effect: OptionPositionEffect | str) -> str:
    return OptionPositionEffect(effect).value.replace("_", " ").title()
