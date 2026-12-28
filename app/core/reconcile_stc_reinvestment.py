"""Reconcile the statement-backed STC receipt and Alkhabeer REIT purchase."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.accounting.models import JournalEntry, JournalLine
from app.accounting.schemas.journal import JournalLineInput
from app.accounting.services.account_resolver import AccountResolver
from app.accounting.services.ledger_service import LedgerService
from app.core.approved_bank_queue_reconciliation import _bank
from app.core.models.entity import Entity
from app.core.models.user import User
from app.document_imports.models import ImportBatch, ImportedOperation
from app.document_imports.snb_capital_orders import source_execution
from app.investing.application.buy_stock_service import BuyStockService
from app.investing.models.broker import Broker
from app.investing.models.portfolio import Portfolio
from app.investing.models.security import Security
from app.investing.models.trade import Trade


_RECEIPT_AT = datetime(2026, 8, 20, 6, 34, 33, tzinfo=UTC)
_PURCHASE_AT = datetime(2026, 8, 20, 10, 6, 49, tzinfo=UTC)
_START = datetime(2026, 8, 19, 21, tzinfo=UTC)
_END = _START + timedelta(days=1)
_RECEIPT = Decimal("205.15")
_QUANTITY = Decimal("36")
_PRICE = Decimal("5.64")
_FEES = Decimal("0.31") + Decimal("0.03")
_COST = _QUANTITY * _PRICE + _FEES
_ORDER = "112608200007181"


def _confirm_draft(row, reference, kind, entity_id):
    if row.status not in {"PENDING", "AWAITING_FINAL"} or row.posting_reference or row.posted_at:
        return
    row.status = "CONFIRMED"
    row.posting_reference = reference
    row.matched_entity_type = kind
    row.matched_entity_id = entity_id
    row.posted_at = datetime.now(UTC)


def reconcile_stc_reinvestment(db):
    """Post only missing sides and commit them together."""
    anchor = _bank(db, 2, "SNB", "7304")
    if anchor is None:
        return {"status": "unverified_owner"}
    owner_id = anchor.user_id
    db.query(User.id).filter(User.id == owner_id).with_for_update().one()
    portfolio = (db.query(Portfolio).join(Entity, Entity.id == Portfolio.entity_id)
                 .join(Broker, Broker.id == Portfolio.broker_id)
                 .filter(Entity.user_id == owner_id, Broker.user_id == owner_id, Portfolio.id == 10,
                         Portfolio.portfolio_number.endswith("8145"), Broker.name == "AlAhli Tadawul")
                 .with_for_update(of=Portfolio).one_or_none())
    if portfolio is None or portfolio.base_currency.code != "SAR":
        return {"status": "unverified_portfolio"}
    securities = {row.symbol: row.id for row in db.query(Security)
                  .filter(Security.symbol.in_(("7010", "4348")), Security.currency_code == "SAR").all()}
    if len(securities) != 2:
        return {"status": "unverified_security"}
    drafts = db.query(ImportedOperation).join(ImportBatch).filter(ImportBatch.user_id == owner_id)
    receipt_draft = drafts.filter(ImportedOperation.id == 3212).with_for_update(of=ImportedOperation).one_or_none()
    if (receipt_draft is None or receipt_draft.currency != "SAR" or receipt_draft.amount != _RECEIPT
            or "STC DIVIDENDS Q2 2026" not in receipt_draft.description.upper()
            or not (receipt_draft.transaction_date or "").startswith("2026-08-20")):
        return {"status": "unverified_receipt"}
    purchase_drafts = []
    for row in drafts.filter(ImportedOperation.source_text.contains(_ORDER)).with_for_update(of=ImportedOperation):
        fill = source_execution(row)
        if (fill is not None and not fill.partial and fill.order == _ORDER
                and fill.portfolio.endswith("8145")
                and (fill.side, fill.symbol, fill.quantity, fill.price, fill.commission, fill.vat)
                == ("BUY", "4348", _QUANTITY, _PRICE, Decimal("0.31"), Decimal("0.03"))):
            purchase_drafts.append(row)

    accounts = AccountResolver(db)
    cash_id = accounts.get_brokerage_cash_account().id
    income_id = accounts.get_dividend_income_account().id
    entries = db.query(JournalEntry).filter(JournalEntry.user_id == owner_id)
    nearby = entries.filter(JournalEntry.transaction_date >= _START - timedelta(days=1),
                            JournalEntry.transaction_date < _END + timedelta(days=1))
    receipt_reference = f"broker-dividend:{portfolio.id}:{securities['7010']}:2026-08-20"
    receipt_entries = (nearby.join(JournalLine)
                       .filter(JournalLine.account_id == cash_id, JournalLine.debit == _RECEIPT).all())
    receipt_matches = [entry for entry in receipt_entries
                       if entry.related_reference in (receipt_reference, f"imported-operation:{receipt_draft.id}")
                       or (entry.related_reference or "").startswith("7010·distribution:")
                       or ("STC" in entry.description.upper() and "DIVIDEND" in entry.description.upper())]
    if len(receipt_matches) > 1 or (receipt_entries and not receipt_matches):
        return {"status": "ambiguous_receipt", "journal_ids": [entry.id for entry in receipt_entries]}
    receipt_entry = receipt_matches[0] if receipt_matches else None
    if receipt_entry is None and (receipt_draft.status == "CONFIRMED" or receipt_draft.posting_reference):
        return {"status": "receipt_already_linked"}

    trades = (db.query(Trade).filter_by(portfolio_id=portfolio.id, security_id=securities["4348"],
                                      side="BUY", quantity=_QUANTITY, price=_PRICE)
              .filter(Trade.trade_date >= (_START - timedelta(days=1)).replace(tzinfo=None),
                      Trade.trade_date < (_END + timedelta(days=1)).replace(tzinfo=None)).all())
    purchase_entries = (nearby.join(JournalLine)
                        .filter(JournalLine.account_id == cash_id, JournalLine.credit == _COST).all())
    if len(trades) > 1 or (purchase_entries and not trades):
        return {"status": "ambiguous_purchase", "journal_ids": [entry.id for entry in purchase_entries]}
    trade = trades[0] if trades else None
    if trade is None and any(row.status == "CONFIRMED" or row.posting_reference for row in purchase_drafts):
        return {"status": "purchase_already_linked"}

    receipt_posted = receipt_entry is None
    purchase_posted = trade is None
    if receipt_posted:
        receipt_entry = LedgerService(db).post(
            user_id=owner_id, transaction_date=_RECEIPT_AT, related_reference=receipt_reference,
            description="STC Q2 2026 dividend receipt · Saudi Stocks",
            lines=[JournalLineInput(account_id=cash_id, debit=_RECEIPT),
                   JournalLineInput(account_id=income_id, credit=_RECEIPT)],
        )
        portfolio.cash_balance += _RECEIPT
    purchase_entry_id = None
    if purchase_posted:
        execution = BuyStockService(db, owner_id).buy(
            portfolio.id, portfolio.broker_id, securities["4348"], _QUANTITY, _PRICE, _FEES, _PURCHASE_AT,
            auto_commit=False,
        )
        trade = execution["trade"]
        execution["journal_entry"].description += " · STC dividend reinvestment"
        purchase_entry_id = execution["journal_entry"].id
    elif len(purchase_entries) == 1:
        purchase_entry_id = purchase_entries[0].id

    _confirm_draft(receipt_draft, receipt_entry.related_reference or receipt_reference, "journal_entry", receipt_entry.id)
    for row in purchase_drafts:
        _confirm_draft(row, f"trade:{trade.id}", "trade", trade.id)
    db.commit()
    return {"status": "complete", "receipt": (receipt_posted, receipt_entry.id),
            "purchase": (purchase_posted, purchase_entry_id), "trade_id": trade.id}
