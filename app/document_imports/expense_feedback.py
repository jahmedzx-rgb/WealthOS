import re

from sqlalchemy.orm import Session

from app.accounting.models.account import Account
from app.accounting.models.journal_entry import JournalEntry
from app.accounting.models.journal_line import JournalLine
from app.mobile_bridge.parser import normalize


HOUSE_MAID_ACCOUNT_CODE = 5940
HOUSE_MAID_CATEGORY = "HOUSE_MAID"

_OUTGOING = re.compile(
    r"^(?:outgoing(?:\s+(?:internal|local)){0,2}\s+transfer|"
    r"(?:حوالة|تحويل)\s+(?:(?:مالية|محلية|داخلية)\s+){0,2}صادرة)\b",
    re.I,
)
_SOURCE = re.compile(
    r"(?:\bfrom\b|من)\s*[:：]?\s*(?:(?:account|حساب)\s*)?[*x•\s]*(\d{4})\b",
    re.I,
)
_DESTINATION = re.compile(r"(?:\bto\b|إلى|الى)\s*[:：]?\s*(.{1,120})", re.I | re.S)
_DESTINATION_ACCOUNT = re.compile(
    r"(?:\b(?:iban|account(?:\s+number)?)\b|رقم\s+الحساب|الحساب|حساب|آيبان|ايبان)"
    r"\s*[:：]?\s*[*x•\s]*(\d{4})\b",
    re.I,
)


def d360_outgoing_transfer_key(sender: str, body: str) -> tuple[str, str] | None:
    """Identify both ends of a D360 transfer without using its amount or date."""
    if re.sub(r"\s+", "", sender.casefold()) != "d360bank":
        return None
    text = " ".join(normalize(body).split())
    if not _OUTGOING.match(text):
        return None
    source = _SOURCE.search(text)
    if source is None:
        return None
    destination = _DESTINATION.search(text, source.end())
    if destination is None:
        return None
    account = _DESTINATION_ACCOUNT.search(destination.group(1))
    if account is None or account.group(1) == source.group(1):
        return None
    return source.group(1), account.group(1)


def described_d360_transfer_key(description: str) -> tuple[str, str] | None:
    sender, _, body = description.partition(" · ")
    return d360_outgoing_transfer_key(sender, body)


def learned_house_maid_transfers(db: Session, user_id: int) -> set[tuple[str, str]]:
    # The owner teaches this rule by categorizing a posted SMS expense. The
    # existing journal lines remain the source of truth if it is reclassified.
    descriptions = (
        db.query(JournalEntry.description)
        .join(JournalLine, JournalLine.journal_entry_id == JournalEntry.id)
        .join(Account, Account.id == JournalLine.account_id)
        .filter(
            JournalEntry.user_id == user_id,
            JournalEntry.related_reference.startswith("bank-expense:"),
            JournalLine.debit > 0,
            Account.code == HOUSE_MAID_ACCOUNT_CODE,
        )
        .all()
    )
    return {
        key for (description,) in descriptions
        if (key := described_d360_transfer_key(description)) is not None
    }
