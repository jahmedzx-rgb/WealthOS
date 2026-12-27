"""Backfill the verified 2026 statements for the Aramco employee portfolio."""

from datetime import UTC, date, datetime, time
from decimal import Decimal

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.accounting.models.journal_entry import JournalEntry, JournalEntryDescriptionAudit
from app.accounting.models.journal_line import JournalLine
from app.accounting.schemas.journal import JournalLineInput
from app.accounting.services.account_resolver import AccountResolver
from app.accounting.services.investment_account_resolver import InvestmentAccountResolver
from app.accounting.services.ledger_service import LedgerService
from app.core.models.entity import Entity
from app.document_imports.models import ImportBatch, ImportedOperation
from app.investing.models.distribution_announcement import DistributionAnnouncement
from app.investing.models.portfolio import Portfolio
from app.investing.models.position import Position
from app.investing.models.security import Security
from app.investing.models.trade import Trade
from app.investing.repositories.trade_repository import TradeRepository
from app.investing.services.distribution_tracking_service import CONFIRMED_RECEIPT_SOURCE


# The initial reconciliation used the January close as its starting point.
# The December statement now lets us split that entry without changing its total.
_SHARE_MOVEMENTS = (
    ("2026-01-31", 467, "12751.26"),
    ("2026-02-03", 13, "359.97"),
    ("2026-03-01", 14, "387.66"),
    ("2026-04-02", 12, "331.69"),
    ("2026-05-03", 13, "359.45"),
    ("2026-06-04", 13, "359.58"),
    ("2026-07-05", 14, "385.70"),
    ("2026-08-23", 13, "358.15"),
    ("2026-09-02", 14, "385.70"),
    ("2026-10-05", 14, "385.70"),
    ("2026-11-22", 13, "356.33"),
)
_SALE_DATE = "2026-04-30"
_SOLD = 280
_SALE_COST = Decimal("7653.24")
_SALE_PRICE = Decimal("27.94")
_SALE_FEES = Decimal("13.59")
_DISTRIBUTIONS = (
    ("2026-03-31", ("167.62",)),
    ("2026-06-09", ("81.10", "4.41")),
    ("2026-08-27", ("90.26", "4.41")),
)


def reconcile_aramco_employee_statements(db: Session) -> dict | None:
    portfolio = (db.query(Portfolio)
        .filter(Portfolio.id == 15, Portfolio.name == "Aramco Employee Share Plan",
                or_(Portfolio.portfolio_number.endswith("9840"), Portfolio.account_identifier.endswith("9840")),
                Portfolio.is_active.is_(True))
        .with_for_update()
        .one_or_none())
    if portfolio is None or portfolio.base_currency.code != "SAR" or not portfolio.broker_id:
        return None
    user_id = db.get(Entity, portfolio.entity_id).user_id
    journal = db.query(JournalEntry).filter(JournalEntry.user_id == user_id)
    prefix = f"portfolio:{portfolio.id}:aramco-2026-statement"
    completion_reference = f"{prefix}:shares:{_SHARE_MOVEMENTS[-1][0]}"
    if journal.filter(JournalEntry.related_reference == completion_reference).first():
        return None

    november = (db.query(DistributionAnnouncement, Security)
        .join(Security, Security.id == DistributionAnnouncement.security_id)
        .filter(DistributionAnnouncement.user_id == user_id,
                DistributionAnnouncement.portfolio_id == portfolio.id,
                DistributionAnnouncement.payment_date == date(2026, 11, 25),
                DistributionAnnouncement.expected_net_amount == Decimal("108.58"),
                DistributionAnnouncement.status == "RECEIVED",
                Security.symbol == "2222", Security.currency_code == "SAR")
        .one_or_none())
    if november is None or journal.filter(
        JournalEntry.related_reference == "account-transfer:imported:2587",
    ).count() != 1:
        return None
    receipt, security = november
    if journal.filter(JournalEntry.related_reference == f"{security.symbol}·distribution:{receipt.id}").count() != 1:
        return None
    if (
        portfolio.cash_balance != 0
        or db.query(Position).filter_by(portfolio_id=portfolio.id).first()
        or db.query(Trade).filter_by(portfolio_id=portfolio.id).first()
        or journal.filter(JournalEntry.related_reference.startswith(prefix)).first()
        or db.query(DistributionAnnouncement).filter(
            DistributionAnnouncement.portfolio_id == portfolio.id,
            DistributionAnnouncement.id != receipt.id,
        ).first()
    ):
        return None

    portfolio.verified_distributions_only = True
    accounts = AccountResolver(db)
    investment = InvestmentAccountResolver(db).resolve(security)
    brokerage_cash = accounts.get_brokerage_cash_account()
    opening_equity = accounts.get_by_code(3150)
    ledger = LedgerService(db)
    quantity = 0
    cost = Decimal("0")
    journal_ids = []
    for day, shares, amount_text in _SHARE_MOVEMENTS:
        amount = Decimal(amount_text)
        initial_snapshot = quantity == 0
        label = "31 Jan statement balance, including Jan share transfer" if initial_snapshot else "Employee plan share transfer"
        reference = f"{prefix}:shares:{day}"
        if initial_snapshot:
            reference = f"opening-{reference}"
        quantity += shares
        cost += amount
        entry = ledger.post(
            user_id=user_id,
            description=f"Aramco 9840 · {label} · {shares} shares",
            transaction_date=datetime.fromisoformat(day).replace(tzinfo=UTC),
            related_reference=reference,
            lines=[
                JournalLineInput(account_id=investment.id, debit=amount),
                JournalLineInput(account_id=opening_equity.id, credit=amount),
            ],
        )
        journal_ids.append(entry.id)
        if day != "2026-04-02":
            continue
        gross = _SOLD * _SALE_PRICE
        net = gross - _SALE_FEES
        trade_date = datetime.fromisoformat(_SALE_DATE)
        TradeRepository(db).create_trade(
            portfolio_id=portfolio.id, broker_id=portfolio.broker_id,
            security_id=security.id, side="SELL", position_effect=None,
            quantity=Decimal(_SOLD), price=_SALE_PRICE, commission=_SALE_FEES, trade_date=trade_date,
        )
        sale = ledger.post(
            user_id=user_id,
            description="Sell · Aramco 9840 · 280 shares · settled 04 May · fees 12.12 + VAT 1.47 SAR",
            transaction_date=trade_date.replace(tzinfo=UTC),
            related_reference=f"{prefix}:sale:{_SALE_DATE}",
            lines=[
                JournalLineInput(account_id=brokerage_cash.id, debit=net),
                JournalLineInput(account_id=investment.id, credit=_SALE_COST),
                JournalLineInput(account_id=accounts.get_by_code(5610).id, debit=_SALE_FEES),
                JournalLineInput(account_id=accounts.get_realized_gain_account().id, credit=gross - _SALE_COST),
            ],
        )
        journal_ids.append(sale.id)
        portfolio.cash_balance += net
        quantity -= _SOLD
        cost -= _SALE_COST

    if (quantity, cost) != (320, Decimal("8767.95")):
        raise ValueError("Aramco position differs from the November statement.")
    db.add(Position(
        portfolio_id=portfolio.id, security_id=security.id,
        quantity=Decimal(quantity), average_cost=cost / quantity,
    ))

    dividend_account = accounts.get_dividend_income_account()
    for day, components in _DISTRIBUTIONS:
        paid_on = date.fromisoformat(day)
        amount = sum(map(Decimal, components))
        announcement = DistributionAnnouncement(
            user_id=user_id, portfolio_id=portfolio.id, security_id=security.id,
            fingerprint=f"confirmed:{portfolio.id}:{security.id}:{day}",
            payment_date=paid_on, eligibility_date=paid_on,
            eligible_quantity=0, amount_per_unit=0,
            expected_gross_amount=amount, expected_net_amount=amount,
            currency_code="SAR", status="RECEIVED",
            source=f"AlAhli Capital cash statement and SMS · {CONFIRMED_RECEIPT_SOURCE}",
        )
        db.add(announcement)
        db.flush()
        reference = f"{security.symbol}·distribution:{announcement.id}"
        entry = ledger.post(
            user_id=user_id,
            description=f"{security.symbol} dividend received · {portfolio.name}",
            transaction_date=datetime.combine(paid_on, time.min, tzinfo=UTC),
            related_reference=reference,
            lines=[
                JournalLineInput(account_id=brokerage_cash.id, debit=amount),
                JournalLineInput(account_id=dividend_account.id, credit=amount),
            ],
        )
        journal_ids.append(entry.id)
        portfolio.cash_balance += amount
        # Close only matching broker receipts; leave bank transfers pending.
        pending = (db.query(ImportedOperation)
            .join(ImportBatch, ImportBatch.id == ImportedOperation.batch_id)
            .filter(ImportBatch.user_id == user_id, ImportedOperation.status == "PENDING",
                    ImportedOperation.posting_reference.is_(None), ImportedOperation.currency == "SAR",
                    ImportedOperation.amount.in_(list(map(Decimal, components))),
                    ImportedOperation.transaction_date.startswith(day),
                    ImportedOperation.description.startswith("SNB-Capital ·"),
                    ImportedOperation.description.contains("6101"))
            .all())
        for row in pending:
            row.status = "CONFIRMED"
            row.posting_reference = reference
            row.matched_entity_type = "distribution_announcement"
            row.matched_entity_id = announcement.id
            row.posted_at = datetime.now(UTC)

    db.commit()
    return {"journal_ids": journal_ids, "shares": quantity, "cost": str(cost)}


def reconcile_aramco_january_opening(db: Session) -> int | None:
    prefix = "portfolio:15:aramco-2026-statement:shares:"
    old_reference = f"opening-{prefix}2026-01-31"
    entry = (db.query(JournalEntry)
        .filter(JournalEntry.related_reference == old_reference)
        .with_for_update()
        .one_or_none())
    if entry is None or entry.transaction_date.date() != date(2026, 1, 31):
        return None
    portfolio = db.get(Portfolio, 15)
    if portfolio is None or portfolio.name != "Aramco Employee Share Plan":
        return None
    if db.get(Entity, portfolio.entity_id).user_id != entry.user_id:
        return None
    if db.query(JournalEntry).filter(
        JournalEntry.user_id == entry.user_id,
        JournalEntry.related_reference.in_([f"opening-{prefix}2026-01-01", f"{prefix}2026-01-05"]),
    ).first():
        return None

    resolver = AccountResolver(db)
    equity = resolver.get_by_code(3150)
    investment = resolver.get_saudi_stocks_account()
    lines = db.query(JournalLine).filter_by(journal_entry_id=entry.id).all()
    by_account = {line.account_id: line for line in lines}
    if len(lines) != 2 or set(by_account) != {equity.id, investment.id}:
        return None
    previous_cost = Decimal("12751.26")
    opening_cost = Decimal("12335.91")
    if (
        (by_account[investment.id].debit, by_account[investment.id].credit) != (previous_cost, 0)
        or (by_account[equity.id].debit, by_account[equity.id].credit) != (0, previous_cost)
    ):
        return None

    description = "Aramco 9840 · Opening balance from December statement · 452 shares"
    db.add(JournalEntryDescriptionAudit(
        journal_entry_id=entry.id, user_id=entry.user_id,
        previous_description=entry.description, new_description=description,
    ))
    entry.description = description
    entry.related_reference = f"opening-{prefix}2026-01-01"
    entry.transaction_date = datetime(2026, 1, 1, tzinfo=UTC)
    by_account[investment.id].debit = opening_cost
    by_account[equity.id].credit = opening_cost
    additional_cost = previous_cost - opening_cost
    transfer = LedgerService(db).post(
        user_id=entry.user_id,
        description="Aramco 9840 · Employee plan share transfer · 15 shares · ref. 293331544 · settled 06 Jan",
        transaction_date=datetime(2026, 1, 5, tzinfo=UTC),
        related_reference=f"{prefix}2026-01-05",
        lines=[
            JournalLineInput(account_id=investment.id, debit=additional_cost),
            JournalLineInput(account_id=equity.id, credit=additional_cost),
        ],
    )
    transfer_id = transfer.id
    db.commit()
    return transfer_id
