"""Apply the statement-reviewed brokerage and internal-transfer batch once."""

from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal

from sqlalchemy import or_

from app.accounting.application.transfer_service import TransferService
from app.accounting.models import JournalEntry, JournalLine
from app.accounting.schemas.journal import JournalLineInput
from app.accounting.schemas.transfer import TransferRequest
from app.accounting.services.account_resolver import AccountResolver
from app.accounting.services.ledger_service import LedgerService
from app.core.approved_bank_queue_reconciliation import _bank, _fingerprint, run_approved_queue
from app.core.models.entity import Entity
from app.document_imports.models import ImportBatch, ImportedOperation
from app.document_imports.snb_capital_orders import source_execution
from app.investing.application.buy_stock_service import BuyStockService
from app.investing.models.broker import Broker
from app.investing.models.portfolio import Portfolio
from app.investing.models.security import Security
from app.investing.models.trade import Trade
from app.investing.services.saudi_security_catalog import SAUDI_SECURITY_CATALOG
from app.mobile_bridge.parser import amount_from_evidence


_REVIEWED = {
    3151: (("dividend", "7010"), "dc9c5fb29ca689a713e21765c1e702ce5279ad8607faac742c19f6967f714837"),
    3176: (("dividend", "4002"), "df1f3381bb9abb8edd528b5ad303a074a590a7f8cc020fc27bbf644227574fe6"),
    3179: (("dividend", "6015"), "afe6e45151197a9d70511435130150d5874bf74e7f7c54ec9e144a1438460254"),
    3180: (("dividend", "7010"), "143538bea3da83225647fff6456406e842bda76ff5c4627d1c18d2447778a6ea"),
    3198: (("dividend", "4348"), "826007d804ad19ea3f6ec986ebff393904e78f4d569cdc2d75ae5d0f129907e3"),
    3277: (("buy", "4348", 2, "5.50", "0.01", "0.00"), "bc75600f2dbef8fc42f0194760e4c5b15add94caccf2420fbd67cc9fd14ffb92"),
    3278: (("dividend", "4348"), "9798a6e7c103bc218f2d7724cfb18ffe26e09a7006083397d6b913cbe7fcf7f6"),
    3268: (("buy", "4703", 11, "6.80", "0.11", "0.01"), "c859f0b8822da4c9909e258ffe34cec79c0e2ac5c2efc7b0022b6fa5cfe29422"),
    3273: (("buy", "3030", 5, "24.98", "0.20", "0.02"), "fbfff7a48c8568d207f0ce923223bd4a2be98f9d0ca4a69af965c56c2afbc280"),
    6171: (("transfer", 3, 10), "40c3fd05a50551c6aa675dd1d65302037c6c839f3f5ee2c45306b38f2317d44d"),
    6172: (("transfer", 2, 10), "50c9e5bd9ead423c5ea27ea78bcb11bf6bbe3f109eedda60697788ffb9bf2db3"),
    6173: (("transfer", 3, 10), "177ed8f0813d429e544a457dae64fcca7924369dca68106445b4f3ef3666e5d1"),
    6174: (("transfer", 3, 10), "dd8eb54f65f5f917945170f93320d4b93ad6e22b59d4126c4fa7b9bf130c3e49"),
    6175: (("transfer", 2, 16), "43e7966fdc58a6453b2d822cc413e6ebffd751dd4625e228f79138c63f1b32ca"),
    6176: (("transfer", 2, 16), "d1a92791cdf27e8dd32a5ceefea221fa13fe6841deebaff99058fe8c18a3d73c"),
    6177: (("transfer", 2, 16), "d77a47e3d1e94d52597a2279871c7a079f59ba799a6e30eb0b5a78f17475da87"),
    6178: (("transfer", 2, 16), "ba4aaade7e3e59fcaa7b0a86ddb13abe3af7e82b5bcdf6326440e96b26561297"),
    6179: (("transfer", 3, 16), "0a3ba94be37bbb1de2c4c89bcb3c324aa675ae9d4202aef1f1eb9870d5b8a720"),
    6180: (("transfer", 3, 16), "52dd6284caeca91f6ee0af866e012dedda202b3d3e2d768fcd644b7938590d25"),
    6181: (("transfer", 3, 16), "e308eef2b2a8dfcd8ba28c031ac433517c2900f05912826628e13635a9e2bb46"),
    6182: (("transfer", 16, 2), "45385d042b4beee2f22942053e9723007fce4657bc96a3fd60da1a1dbfd3ccea"),
    6183: (("transfer", 16, 2), "0bdceac3fd3e49098f84b5964e871928c74ee77df15154fbfeebc3bef2e09ecf"),
    6184: (("transfer", 3, 16), "1cdbea4100215fe8dfc7fe271f33ce4fc82d9acc287aed48de1ec545c548470c"),
    6150: (("transfer", 4, 3), "d9535544bce9a4e35d3522296457d5a8b2625e52fbbf61e4a317ff89ec4861e4"),
    6151: (("transfer", 4, 3), "b52616eae7bdc42c64caf4e458a403e875deb2b8497b54a4fb3d84156484466f"),
    6152: (("transfer", 4, 3), "8f6b8233e6b01bab06f52a33b5ae7f12396ce4df13d875bbc1769928738be76f"),
    3270: (("bilad_distribution", "9403"), None),
}
_BANKS = {2: ("SNB", "7304"), 3: ("SNB", "2305"), 4: ("D360", "6042"),
          10: ("BSF", "0202"), 16: ("NEO", "5500")}
_SAUDI = timezone(timedelta(hours=3))


def _duplicate(db, user_id, row, start):
    candidates = (db.query(JournalEntry).join(JournalLine)
                  .filter(JournalEntry.user_id == user_id,
                          JournalEntry.transaction_date >= start - timedelta(days=1),
                          JournalEntry.transaction_date < start + timedelta(days=2),
                          or_(JournalLine.debit == row.amount, JournalLine.credit == row.amount)).all())
    for entry in candidates:
        # The two SAR 7,000 transfers have the same date and source bank account.
        # The existing entry credits Wadaie; this message credits NEO.
        if (row.id == 6180 and entry.id == 879 and entry.related_reference == "account-transfer:imported:3019"
                and "3774" in entry.description and "2305" in entry.description):
            continue
        return entry
    return None


def _process(db, operation_id, instructions, fingerprint):
    anchor = _bank(db, 2, *_BANKS[2])
    if anchor is None:
        return "unverified_owner", None
    user_id = anchor.user_id
    row = (db.query(ImportedOperation).join(ImportBatch)
           .filter(ImportBatch.user_id == user_id, ImportedOperation.id == operation_id)
           .with_for_update(of=ImportedOperation).one_or_none())
    if row is None or row.currency != "SAR" or not row.transaction_date:
        return "missing", None
    if row.status != "PENDING" or row.posting_reference is not None:
        return "already_reviewed", row.matched_entity_id
    stamp = datetime.fromisoformat(row.transaction_date)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=_SAUDI)
    start = datetime.combine(stamp.astimezone(_SAUDI).date(), time.min, _SAUDI)
    kind, *details = instructions
    if kind == "bilad_distribution":
        amount = Decimal("5.21")
        evidence = " ".join(row.source_text.upper().split())
        if (start.date() != date(2026, 10, 19)
                or " | SNB-CAPITAL | " not in evidence
                or "ALBILAD INVESTMENT COMPANY" not in evidence
                or "NVN4 ALBISARI" not in evidence
                or row.amount not in (None, Decimal("0"), amount)
                or amount_from_evidence(row.source_text, row.description) != amount):
            return "unverified_bilad_receipt", None
        row.amount = amount
    elif row.amount is None or _fingerprint(row) != fingerprint:
        return "changed", None
    entity_type = "journal_entry"
    entity_id = None
    duplicate = _duplicate(db, user_id, row, start)
    if duplicate is not None:
        return "possible_duplicate", duplicate.id

    if kind == "transfer":
        source_id, destination_id = details
        source = _bank(db, source_id, *_BANKS[source_id], user_id)
        destination = _bank(db, destination_id, *_BANKS[destination_id], user_id)
        if source is None or destination is None:
            return "unverified_account", None
        row.operation_type = "Transfer"
        if destination_id == 10:
            row.manual_operation_type = "Transfer"
        entry = TransferService(db, user_id).execute(TransferRequest(
            from_account_code=1120, to_account_code=1120, from_bank_account_id=source.id,
            to_bank_account_id=destination.id, imported_operation_id=row.id,
            amount=row.amount, transaction_date=stamp, description=row.description[:255],
        ), auto_commit=False)
    else:
        portfolio = (db.query(Portfolio).join(Entity, Entity.id == Portfolio.entity_id)
                     .join(Broker, Broker.id == Portfolio.broker_id)
                     .filter(Entity.user_id == user_id, Portfolio.id == 10, Portfolio.name == "Saudi Stocks",
                             Portfolio.portfolio_number.endswith("8145"), Broker.name == "AlAhli Tadawul")
                     .with_for_update(of=Portfolio).one_or_none())
        if portfolio is None or portfolio.base_currency.code != "SAR":
            return "unverified_portfolio", None
        symbol = details[0]
        security = db.query(Security).filter_by(symbol=symbol, currency_code="SAR").one_or_none()
        if security is None:
            catalog_item = next((item for item in SAUDI_SECURITY_CATALOG if item.symbol == symbol), None)
            if catalog_item is None:
                return "unverified_security", None
            security = Security(
                symbol=catalog_item.symbol, market_symbol=catalog_item.market_symbol,
                name=catalog_item.name_en or catalog_item.name, security_type=catalog_item.security_type,
                exchange="SAUDI_EXCHANGE", currency_code="SAR", is_active=True,
            )
            db.add(security)
            db.flush()
        if kind == "buy":
            quantity, price, fee, tax = map(Decimal, details[1:])
            execution = source_execution(row)
            if (execution is None or execution.partial or execution.side != "BUY" or execution.symbol != symbol
                    or (execution.quantity, execution.price, execution.commission, execution.vat)
                    != (quantity, price, fee, tax) or quantity * price + fee + tax != row.amount):
                return "unverified_execution", None
            if db.query(Trade.id).filter(
                Trade.portfolio_id == portfolio.id, Trade.security_id == security.id, Trade.side == "BUY",
                Trade.quantity == quantity, Trade.price == price,
                Trade.trade_date >= (start - timedelta(days=1)).astimezone(UTC).replace(tzinfo=None),
                Trade.trade_date < (start + timedelta(days=2)).astimezone(UTC).replace(tzinfo=None),
            ).first():
                return "possible_duplicate_trade", None
            posted = BuyStockService(db, user_id).buy(
                portfolio.id, portfolio.broker_id, security.id, quantity, price, fee + tax, stamp,
                auto_commit=False,
            )
            entry = posted["journal_entry"]
            entity_type, entity_id = "trade", posted["trade"].id
        else:
            accounts = AccountResolver(db)
            reference = f"broker-dividend:{portfolio.id}:{security.id}:{start.date()}"
            description = row.description[:255]
            if kind == "bilad_distribution":
                row.operation_type = "Income"
                row.manual_operation_type = "Income"
                description = "Albilad Saudi Sovereign Sukuk ETF distribution · Saudi Stocks"
            entry = LedgerService(db).post(
                user_id=user_id, description=description, transaction_date=stamp,
                related_reference=reference, lines=[
                    JournalLineInput(account_id=accounts.get_brokerage_cash_account().id, debit=row.amount),
                    JournalLineInput(account_id=accounts.get_dividend_income_account().id, credit=row.amount),
                ],
            )
            portfolio.cash_balance += row.amount
    row.status = "CONFIRMED"
    row.posting_reference = f"trade:{entity_id}" if entity_type == "trade" else entry.related_reference
    row.matched_entity_type = entity_type
    row.matched_entity_id = entity_id or entry.id
    row.posted_at = datetime.now(UTC)
    db.flush()
    if not db.query(ImportedOperation.id).filter_by(batch_id=row.batch_id, status="PENDING").first():
        row.batch.status = "COMPLETED"
    db.commit()
    return "posted", entry.id


def reconcile_approved_capital_and_transfers(database_engine):
    return run_approved_queue(database_engine, _REVIEWED, _process)
