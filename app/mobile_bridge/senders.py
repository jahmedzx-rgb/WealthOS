import re


def sender_identity_key(value: str) -> str:
    """Return a stable sender-ID key without merging bank and broker brands."""
    return re.sub(r"[^a-z0-9]+", "", value.casefold())


SENDER_GROUPS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "snb": ("SNB", "BANK", ("SNB", "SNB-AlAhli", "SNB AlAhli")),
    "snbcapital": ("SNB Capital", "BROKER", ("SNB Capital", "SNB-Capital", "SNBCapital")),
    "alinma": ("Alinma Bank", "BANK", ("alinma", "Alinma")),
    "alinmacapital": ("Alinma Capital", "BROKER", ("alinmaCPTL", "Alinma Capital", "AlinmaCapital")),
    "alrajhibank": ("Al Rajhi Bank", "BANK", ("AlRajhiBank", "ALRajhiBank", "Al Rajhi Bank", "ALRAJHI")),
    "alrajhicapital": ("Al Rajhi Capital", "BROKER", ("ALRajhiCPTL", "Al Rajhi Capital", "AlRajhiCapital")),
    "anb": ("ANB", "BANK", ("ANB", "anb")),
    "d360": ("D360 Bank", "BANK", ("D360 Bank", "D360")),
    "emiratesnbd": ("EmiratesNBD", "BANK", ("EmiratesNBD", "NBD")),
    "jazirabank": ("Bank AlJazira", "BANK", ("Jazira Bank", "Bank AlJazira", "BankAlJazira")),
    "bankalbilad": ("Bank Albilad", "BANK", ("BankAlbilad", "Bank Albilad")),
    "riyadbank": ("Riyad Bank", "BANK", ("RiyadBank", "Riyad Bank")),
    "stcbank": ("STC Bank", "BANK", ("STC Bank", "STCBank")),
    "visionbank": ("Vision Bank", "BANK", ("Vision Bank", "VisionBank")),
    "barq": ("barq app", "WALLET", ("barq app", "barq")),
    "abyantrade": ("Abyan Trade", "BROKER", ("Abyan Trade", "AbyanTrade")),
    "abyan": ("Abyan Capital", "ASSET_MANAGER", ("ABYAN", "Abyan")),
    "afaqcapital": ("Afaq Capital", "ALTERNATIVE_INVESTMENT", ("AfaqCapital", "Afaq Capital")),
    "ejar": ("Ejar", "RENTAL_PLATFORM", ("EJAR", "Ejar", "إيجار")),
    "alkhabeer": ("Alkhabeer Capital", "BROKER", ("Alkhabeer", "Alkhabeer Capital")),
}


ALIAS_TO_GROUP = {
    sender_identity_key(alias): group
    for group, (_, _, aliases) in SENDER_GROUPS.items()
    for alias in aliases
}


def sender_group(value: str) -> str:
    key = sender_identity_key(value)
    return ALIAS_TO_GROUP.get(key, key)


def canonical_sender(value: str) -> str:
    group = sender_group(value)
    details = SENDER_GROUPS.get(group)
    return details[0] if details else value.strip()


def sender_category(value: str) -> str:
    details = SENDER_GROUPS.get(sender_group(value))
    return details[1] if details else "FINANCIAL_INSTITUTION"


def sender_is_allowed(sender: str, allowlist: list[str] | set[str]) -> bool:
    allowed_groups = {sender_group(item) for item in allowlist if item.strip()}
    return not allowed_groups or sender_group(sender) in allowed_groups


def aliases_for(value: str) -> tuple[str, ...]:
    details = SENDER_GROUPS.get(sender_group(value))
    return details[2] if details else (value.strip(),)
