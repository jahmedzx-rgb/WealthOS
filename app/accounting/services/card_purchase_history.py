from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from hashlib import sha256

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.accounting.models.account import Account
from app.accounting.models.credit_card_account import CreditCardAccount
from app.accounting.models.journal_entry import JournalEntry, JournalEntryDescriptionAudit
from app.accounting.models.journal_line import JournalLine
from app.accounting.models.month_close import MonthClose
from app.accounting.schemas.journal import JournalLineInput
from app.accounting.services.account_resolver import AccountResolver
from app.accounting.services.card_statement_service import SAUDI, aware, month_day, statement_view
from app.accounting.services.ledger_service import LedgerService


class StatementPurchase(BaseModel):
    purchased_on: date
    posted_on: date
    merchant: str = Field(min_length=2, max_length=120, pattern=r"\S")
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    occurrence: int = Field(default=1, ge=1, le=100)


class HistoricalCardPurchases(BaseModel):
    purchases: list[StatementPurchase] = Field(min_length=1, max_length=250)
    preview: bool = True
    covered_statement_on: date | None = None


class HistoricalCardOpening(BaseModel):
    opening_date: date
    opening_balance: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    preview: bool = True

_ZERO_OPENING_PREFIX = "Statement checkpoint · Zero historical opening "


def historical_zero_opening_date(db: Session, card: CreditCardAccount) -> date | None:
    audit = (db.query(JournalEntryDescriptionAudit).join(JournalEntry, JournalEntry.id == JournalEntryDescriptionAudit.journal_entry_id)
             .filter(JournalEntryDescriptionAudit.user_id == card.user_id,
                     JournalEntry.user_id == card.user_id,
                     JournalEntry.related_reference.in_((f"opening-credit-card:{card.id}", f"credit-card:{card.id}")),
                     JournalEntryDescriptionAudit.new_description.startswith(_ZERO_OPENING_PREFIX))
             .order_by(JournalEntryDescriptionAudit.id.desc()).first())
    if audit is None:
        return None
    try:
        return date.fromisoformat(audit.new_description[len(_ZERO_OPENING_PREFIX):].split(" · ", 1)[0])
    except ValueError:
        return None


def card_opening_checkpoint(db: Session, user_id: int, card_id: int, *, allow_legacy_purchase_opening: bool = False):
    card = db.query(CreditCardAccount).filter_by(user_id=user_id, id=card_id, is_active=True).with_for_update().one_or_none()
    if card is None or not card.auto_statement_started_at or card.currency_code != "SAR":
        raise ValueError("A SAR card with an existing opening balance is required.")
    baseline = aware(card.auto_statement_started_at)
    baseline_day = baseline.astimezone(SAUDI).date()
    accounts = AccountResolver(db)
    liability = accounts.get_by_code(2110)
    reference = f"opening-credit-card:{card.id}"
    checkpoint_reference = reference + ":statement-start-checkpoint"
    checkpoint = db.query(JournalEntry.id).filter_by(user_id=user_id, related_reference=checkpoint_reference).first()
    references = (checkpoint_reference,) if checkpoint else (reference, f"credit-card:{card.id}")
    opening = (db.query(JournalEntry, JournalLine)
               .join(JournalLine, JournalLine.journal_entry_id == JournalEntry.id)
               .filter(JournalEntry.user_id == user_id,
                       JournalEntry.related_reference.in_(references),
                       JournalLine.account_id == liability.id, JournalLine.credit > 0).all())
    if len(opening) != 1:
        raise ValueError("A single opening journal must match the card's opening date.")
    # The issued statement balance can be updated independently of opening debt.
    opening_entry, opening_debt = opening[0]
    opening_at = aware(opening_entry.transaction_date)
    opening_day = opening_at.astimezone(SAUDI).date()
    if opening_day != baseline_day:
        legacy_opening = (allow_legacy_purchase_opening and opening_entry.related_reference == f"credit-card:{card.id}"
                          and opening_day == baseline_day - timedelta(days=1)
                          and opening_debt.credit == card.auto_statement_opening_balance)
        if not legacy_opening:
            raise ValueError("A single opening journal must match the card's opening date.")
        baseline, baseline_day = opening_at, opening_day
    equity_line = (db.query(JournalLine).join(Account, Account.id == JournalLine.account_id)
                   .filter(JournalLine.journal_entry_id == opening_entry.id, Account.code.in_((3150, 3200)),
                           JournalLine.debit == opening_debt.credit, JournalLine.credit == 0).one_or_none())
    if equity_line is None:
        raise ValueError("The opening journal must contain the corresponding opening equity debit.")
    return card, baseline, baseline_day, liability, opening_entry, opening_debt, equity_line


def set_historical_card_opening(db: Session, user_id: int, card_id: int, request: HistoricalCardOpening) -> dict:
    if request.opening_balance == 0:
        card = db.query(CreditCardAccount).filter_by(
            user_id=user_id, id=card_id, is_active=True, currency_code="SAR",
        ).with_for_update().one_or_none()
        if card is None or not card.auto_statement_started_at:
            raise ValueError("An active SAR card with a statement checkpoint is required.")
        checkpoint_date = aware(card.auto_statement_started_at).astimezone(SAUDI).date()
        if request.opening_date >= checkpoint_date:
            raise ValueError("The opening date must be earlier than the existing statement checkpoint.")
        existing = db.query(JournalEntry.id).filter_by(
            user_id=user_id, related_reference=f"opening-credit-card:{card.id}:statement-start-checkpoint",
        ).first()
        recorded_date = historical_zero_opening_date(db, card)
        if existing or recorded_date not in (None, request.opening_date):
            raise ValueError("A different historical opening is already confirmed.")
        checkpoints = db.query(JournalEntry).filter(
            JournalEntry.user_id == user_id,
            JournalEntry.related_reference.in_((f"opening-credit-card:{card.id}", f"credit-card:{card.id}")),
        ).all()
        if len(checkpoints) != 1:
            raise ValueError("A single existing opening journal is required to record the historical date.")
        checkpoint = checkpoints[0]
        if not request.preview and recorded_date is None:
            old_description = checkpoint.description
            checkpoint.description = f"{_ZERO_OPENING_PREFIX}{request.opening_date} · {card.card_name} •• {card.last4}"
            db.add(JournalEntryDescriptionAudit(journal_entry_id=checkpoint.id, user_id=user_id,
                                               previous_description=old_description, new_description=checkpoint.description))
            db.commit()
            recorded_date = request.opening_date
        return {"opening_date": request.opening_date, "opening_balance": request.opening_balance,
                "checkpoint_date": checkpoint_date, "current_balance": card.current_balance,
                "status": "recorded" if recorded_date else "ready"}

    card, baseline, baseline_day, liability, checkpoint, opening_debt, equity = card_opening_checkpoint(db, user_id, card_id)
    if request.opening_date >= baseline_day:
        raise ValueError("The opening date must be earlier than the existing statement checkpoint.")
    reference = f"opening-credit-card:{card.id}"
    result = {"opening_date": request.opening_date, "opening_balance": request.opening_balance,
              "checkpoint_date": baseline_day, "checkpoint_balance": opening_debt.credit,
              "current_balance": card.current_balance}
    if historical_zero_opening_date(db, card):
        raise ValueError("A different historical opening is already confirmed.")
    if checkpoint.related_reference == reference + ":statement-start-checkpoint":
        existing = (db.query(JournalEntry, JournalLine)
                    .join(JournalLine, JournalLine.journal_entry_id == JournalEntry.id)
                    .filter(JournalEntry.user_id == user_id, JournalEntry.related_reference == reference,
                            JournalLine.account_id == liability.id).one())
        if (aware(existing[0].transaction_date).astimezone(SAUDI).date() != request.opening_date
                or existing[1].credit != request.opening_balance):
            raise ValueError("A different historical opening is already confirmed.")
        return {**result, "status": "recorded"}
    if db.query(MonthClose.id).filter(MonthClose.user_id == user_id, MonthClose.status == "CLOSED",
                                      MonthClose.period_start <= baseline_day,
                                      MonthClose.period_end >= request.opening_date).first():
        raise ValueError("A closed accounting period overlaps the affected balance history.")
    if request.preview:
        return {**result, "status": "ready"}

    previous_description = checkpoint.description
    checkpoint.description = f"Statement balance checkpoint · {card.card_name} •• {card.last4} · {baseline_day}"
    checkpoint.related_reference = reference + ":statement-start-checkpoint"
    db.add(JournalEntryDescriptionAudit(journal_entry_id=checkpoint.id, user_id=user_id,
                                       previous_description=previous_description, new_description=checkpoint.description))
    ledger = LedgerService(db)
    ledger.post(
        user_id=user_id, transaction_date=datetime.combine(request.opening_date, time.min, UTC),
        related_reference=reference,
        description=f"Statement-confirmed opening · {card.card_name} •• {card.last4} · {request.opening_date}",
        lines=[JournalLineInput(account_id=equity.account_id, debit=request.opening_balance),
               JournalLineInput(account_id=liability.id, credit=request.opening_balance)],
    )
    ledger.post(
        user_id=user_id, transaction_date=baseline,
        related_reference=reference + ":statement-start-opening-offset",
        description=f"Historical opening offset in statement checkpoint · {card.card_name} •• {card.last4} · JE-{checkpoint.id}",
        lines=[JournalLineInput(account_id=liability.id, debit=request.opening_balance),
               JournalLineInput(account_id=equity.account_id, credit=request.opening_balance)],
    )
    db.commit()
    return {**result, "status": "recorded"}


def reconcile_card_purchases(db: Session, user_id: int, card_id: int, request: HistoricalCardPurchases) -> dict:
    card, baseline, baseline_day, liability, checkpoint, _, equity_line = card_opening_checkpoint(
        db, user_id, card_id, allow_legacy_purchase_opening=True,
    )
    accounts = AccountResolver(db)
    covered_on = request.covered_statement_on
    if covered_on is not None:
        cutoff = statement_view(db, card)["statement_cutoff_date"]
        if (covered_on < baseline_day or datetime.combine(covered_on, time(23, 59, 59), SAUDI) > datetime.now(UTC)
                or not cutoff or covered_on > cutoff
                or not card.statement_cutoff_day
                or covered_on != month_day(covered_on.year, covered_on.month, card.statement_cutoff_day)):
            raise ValueError("Use a closed, issued statement date for this card.")
    historical_opening = historical_zero_opening_date(db, card)
    if checkpoint.related_reference == f"opening-credit-card:{card.id}:statement-start-checkpoint":
        entry = db.query(JournalEntry).filter_by(user_id=user_id, related_reference=f"opening-credit-card:{card.id}").one()
        historical_opening = aware(entry.transaction_date).astimezone(SAUDI).date()

    purchase_ref = f"credit-card-expense:{card.id}"
    marker = f"opening-credit-card:{card.id}:historical-purchase:"
    covered_marker = f"opening-credit-card:{card.id}:statement-history-entry:"
    old_rows = (db.query(JournalEntry, JournalLine).join(JournalLine, JournalLine.journal_entry_id == JournalEntry.id)
                .join(Account, Account.id == JournalLine.account_id)
                .filter(JournalEntry.user_id == user_id, JournalEntry.related_reference == purchase_ref,
                        Account.code == 2110, JournalLine.credit > 0).all())
    old_adjustments = {row[0] for row in db.query(JournalEntry.related_reference)
                       .filter(JournalEntry.user_id == user_id, JournalEntry.related_reference.startswith(marker)).all()}
    covered_purchases = {}
    if covered_on is not None:
        offsets = db.query(JournalEntry.related_reference, JournalEntry.description).filter(
            JournalEntry.user_id == user_id, JournalEntry.related_reference.startswith(covered_marker),
            JournalEntry.description.startswith("Statement purchase offset · "),
        ).all()
        covered_purchases = {description.rsplit(" · ", 1)[-1]: int(reference.removeprefix(covered_marker))
                             for reference, description in offsets}
    closed = db.query(MonthClose).filter_by(user_id=user_id, status="CLOSED").all()
    history_expense = accounts.get_by_code(5900)
    ledger = LedgerService(db)
    result = []
    seen = set()

    for item in request.purchases:
        if covered_on is not None and (item.purchased_on > item.posted_on or not baseline_day <= item.posted_on <= covered_on):
            raise ValueError("Each covered purchase must settle between the opening date and the issued statement.")
        if covered_on is None and not item.purchased_on <= item.posted_on < baseline_day:
            raise ValueError("Every purchase and its bank posting must predate the opening balance.")
        if historical_opening and item.posted_on < historical_opening:
            raise ValueError("The bank posting predates the confirmed historical opening balance.")
        merchant = " ".join(item.merchant.split())
        fingerprint = f"{item.purchased_on}|{item.posted_on}|{item.amount:.2f}|{merchant.casefold()}|{item.occurrence}"
        key = sha256(fingerprint.encode()).hexdigest()[:24]
        reference = marker + key
        if reference in seen:
            raise ValueError("The same statement row appears more than once in this batch.")
        seen.add(reference)
        row = {"date": item.purchased_on, "merchant": merchant, "amount": item.amount}
        if reference in old_adjustments:
            result.append({**row, "status": "already_recorded"})
            continue
        if key in covered_purchases:
            result.append({**row, "status": "already_recorded", "journal_entry_id": covered_purchases[key]})
            continue
        offset_day = item.purchased_on if covered_on is not None else baseline_day
        if any(period.period_start <= day <= period.period_end for period in closed
               for day in (item.purchased_on, offset_day)):
            result.append({**row, "status": "closed_period"})
            continue
        if any(line.credit == item.amount and item.purchased_on - timedelta(days=1) <=
               aware(entry.transaction_date).astimezone(SAUDI).date() <= item.posted_on + timedelta(days=1)
               for entry, line in old_rows):
            result.append({**row, "status": "review_existing"})
            continue
        if request.preview:
            result.append({**row, "status": "ready"})
            continue
        purchase_at = datetime.combine(item.purchased_on, time(12), SAUDI)
        entry = ledger.post(
            user_id=user_id, transaction_date=purchase_at,
            related_reference=purchase_ref,
            description=f"{merchant} · Statement card •• {card.last4} · bank posting {item.posted_on}",
            lines=[JournalLineInput(account_id=history_expense.id, debit=item.amount),
                   JournalLineInput(account_id=liability.id, credit=item.amount)],
        )
        ledger.post(
            user_id=user_id, transaction_date=purchase_at if covered_on is not None else baseline,
            related_reference=covered_marker + str(entry.id) if covered_on is not None else reference,
            description=(f"Statement purchase offset · •• {card.last4} · {covered_on} · JE-{entry.id} · {key}" if covered_on is not None
                         else f"Card •• {card.last4} · opening balance offset · JE-{entry.id}"),
            lines=[JournalLineInput(account_id=liability.id, debit=item.amount),
                   JournalLineInput(account_id=equity_line.account_id, credit=item.amount)],
        )
        result.append({**row, "status": "posted", "journal_entry_id": entry.id})
    if not request.preview:
        db.commit()
    return {"opening_date": baseline_day, "card_balance": card.current_balance,
            "covered_statement_on": covered_on, "rows": result}
