import re
from decimal import Decimal


OPTION_CONTRACT_MULTIPLIER = Decimal("100")
_COMPACT_OCC = re.compile(
    r"^(?P<underlying>[A-Z]{1,6})(?P<expiry>\d{6})(?P<option_type>[CP])(?P<strike>\d{8})$",
    re.I,
)
_LONG_COMPACT = re.compile(
    r"^(?P<underlying>[A-Z]{1,6})(?P<expiry>\d{8})(?P<option_type>[CP])(?P<strike>\d+(?:\.\d+)?)$",
    re.I,
)


def contract_multiplier(security_type: str) -> Decimal:
    return OPTION_CONTRACT_MULTIPLIER if security_type == "OPTION" else Decimal("1")


def option_contract_parts(symbol: str) -> tuple[str, str] | None:
    normalized = symbol.strip().upper().replace(" ", "")
    match = _COMPACT_OCC.fullmatch(normalized) or _LONG_COMPACT.fullmatch(normalized)
    if match:
        return match.group("underlying"), "CALL" if match.group("option_type").upper() == "C" else "PUT"
    separated = re.match(r"^(?P<underlying>[A-Z.]+)-.*?(?P<option_type>[CP])(?:-|$)", normalized)
    if separated:
        return separated.group("underlying"), "CALL" if separated.group("option_type").upper() == "C" else "PUT"
    return None
