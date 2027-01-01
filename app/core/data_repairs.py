import re
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy.orm import Session

from app.accounting.models.account import Account
from app.accounting.models.bank_account import BankAccount
from app.accounting.models.journal_entry import JournalEntry, JournalEntryDescriptionAudit
from app.accounting.models.journal_line import JournalLine
from app.core.models.entity import Entity
from app.document_imports.models import ImportBatch, ImportedOperation
from app.document_imports.classification_feedback import classification_feedback_key, operation_feedback_key
from app.investing.models.broker import Broker
from app.investing.models.investment_platform import InvestmentPlatform
from app.investing.models.portfolio import Portfolio
from app.investing.models.security import Security
from app.investing.models.trade import Trade
from app.investing.application.buy_stock_service import BuyStockService
from app.investing.application.sell_stock_service import SellStockService
from app.investing.services.saudi_security_catalog import SAUDI_SECURITY_CATALOG
from app.accounting.application.add_cash_service import AddCashService
from app.accounting.schemas.add_cash import AddCashRequest
from app.accounting.schemas.journal import JournalLineInput
from app.accounting.services.account_resolver import AccountResolver
from app.accounting.services.ledger_service import LedgerService


_SNB_CAPITAL_TRANSFER_DESCRIPTION = (
    "SNB-Capital · تم تحويل مبلغ 100.00 ر.س من الحساب الجاري (305**964) الى الحساب "
    "الاستثماري 84700626072802 بتاريخ 10:41:57 2026-11-05. مجموع الرصيد الاستثماري "
    "المتاح هو 101.37 ر.س رمز العملية 20261105003252"
)
_TRANSFER_AMOUNT = Decimal("100.00")
_WADAIE_INCOME_DESCRIPTION = (
    "Wadaie deposit income · AlAhli Tadawul · Saudi Stocks · SAR 100.00"
)
_WADAIE_BANK_INCOME_ENTRIES = {
    406: Decimal("252.13"),
    407: Decimal("500.00"),
}


def repair_bsf_reversed_amount_drafts(db: Session) -> list[int]:
    """Re-read the verified BSF drafts that parsed their destination as 202."""
    from app.api.v1.mobile_bridge import repair_specific_mobile_operations
    from app.core.models.user import User

    verified_ids = (3463, 3466, 3467, 3482, 3485, 3490, 3491)
    rows = (db.query(ImportedOperation.id, ImportBatch.user_id)
        .join(ImportBatch, ImportBatch.id == ImportedOperation.batch_id)
        .filter(ImportedOperation.id.in_(verified_ids), ImportedOperation.status == "PENDING",
                ImportedOperation.amount == Decimal("202"), ImportedOperation.description.startswith("BSF ·"))
        .all())
    corrected = []
    for user_id in {row.user_id for row in rows}:
        result = repair_specific_mobile_operations(
            operation_ids=[row.id for row in rows if row.user_id == user_id],
            db=db, user=db.get(User, user_id),
        )
        corrected.extend(result["refreshed_ids"])
    return corrected

# AlAhli Tadawul November 2026 cash statement matched to the exact phone
# notifications that are still pending in the review queue.  The statement's
# running balance reconciles from SAR 1.37 to SAR 1.33, so these are the cash
# effects (including commission and VAT), not merely the displayed share price.
_SNB_CAPITAL_NOVEMBER_STATEMENT_MATCHES = {
    2566: ("Transfer", Decimal("22.10"), "20261111002188"),
    2567: ("Trade", Decimal("86.07"), "122611110001297"),
    2568: ("Trade", Decimal("33.12"), "122611110001297"),
    2569: ("Trade", Decimal("5.37"), "122611110001478"),
    2570: ("Income", Decimal("8.03"), "ALBILAD INVESTMENT"),
    2571: ("Trade", Decimal("8.05"), "072611170007436"),
    2572: ("Income", Decimal("205.15"), "STC DIVIDENDS"),
    2573: ("Trade", Decimal("180.05"), "022611190000464"),
    2574: ("Trade", Decimal("20.55"), "022611190000489"),
    2575: ("Trade", Decimal("2.68"), "022611190000498"),
    2578: ("Income", Decimal("4.32"), "SEDCO Capital"),
    2579: ("Trade", Decimal("5.29"), "092611260002561"),
    2581: ("Trade", Decimal("93.64"), "102611050002669"),
    2582: ("Trade", Decimal("6.75"), "102611050002684"),
}

_SNB_CAPITAL_NOVEMBER_SALE_SMS = (
    (
        Decimal("25.49"),
        "تم تنفيذ أمر بيع رقم 012611110001106. تنفيذ جزئي بتاريخ 2026-11-11 10:10:00 "
        "للرمز 4347 - الشركة بنيان ريت (الكمية المنفذة 3، سعر التنفيذ 8.51 ريال) "
        "المحفظة 01124848145 العمولة: 0.04 ريال. ضريبة القيمة المضافة 0 ريال، "
        "صافي المبلغ المنفذ: 25.49 ريال.",
    ),
    (
        Decimal("76.44"),
        "تم تنفيذ أمر بيع رقم 012611110001106 للرمز 4347 - الشركة بنيان ريت "
        "(بتاريخ 2026-11-11 10:10:00، الكمية المنفذة 12، سعر التنفيذ 8.510000 ريال) "
        "المحفظة 01124848145 العمولة: 0.17 ريال. ضريبة القيمة المضافة 0.02 ريال، "
        "المبلغ المنفذ: 101.93 ريال.",
    ),
)

_SNB_CAPITAL_NOVEMBER_POSTING_PLAN = (
    # operation, kind, symbol, quantity, price, all-in fee / cash amount
    (2581, "BUY", "4347", Decimal("12"), Decimal("7.79"), Decimal("0.16")),
    (2582, "BUY", "4703", Decimal("1"), Decimal("6.74"), Decimal("0.01")),
    (2865, "SELL", "4347", Decimal("3"), Decimal("8.51"), Decimal("0.04")),
    (2866, "SELL", "4347", Decimal("9"), Decimal("8.51"), Decimal("0.15")),
    (2566, "TRANSFER", None, None, None, Decimal("22.10")),
    (2567, "BUY", "4703", Decimal("13"), Decimal("6.61"), Decimal("0.14")),
    (2568, "BUY", "4703", Decimal("5"), Decimal("6.61"), Decimal("0.07")),
    (2569, "BUY", "4348", Decimal("1"), Decimal("5.36"), Decimal("0.01")),
    (2570, "INCOME", None, None, None, Decimal("8.03")),
    (2571, "BUY", "6015", Decimal("3"), Decimal("2.68"), Decimal("0.01")),
    (2572, "INCOME", None, None, None, Decimal("205.15")),
    (2573, "BUY", "9403", Decimal("22"), Decimal("8.17"), Decimal("0.31")),
    (2574, "BUY", "4348", Decimal("4"), Decimal("5.13"), Decimal("0.03")),
    (2575, "BUY", "6015", Decimal("1"), Decimal("2.68"), Decimal("0.00")),
    (2578, "INCOME", None, None, None, Decimal("4.32")),
    (2579, "BUY", "6015", Decimal("2"), Decimal("2.64"), Decimal("0.01")),
)

# Two Abyan US covered-call fills that are fully matched between the phone
# notifications and the November broker statement.  The statement supplies
# the all-in USD commission that is not present in the SMS.  UUUU is
# intentionally excluded until older records prove the historical 200-share
# cover for its two contracts.
_ABYAN_US_NOVEMBER_CONFIRMED_CALLS = (
    # imported operation, option symbol, contracts, premium, all-in commission
    (1925, "ZETA261113C00036500", Decimal("1"), Decimal("0.60"), Decimal("2.46")),
    (1939, "FEPI270416C00037000", Decimal("1"), Decimal("1.00"), Decimal("2.46")),
)


def _last_four(value: str | None) -> str:
    digits = re.sub(r"\D", "", value or "")
    return digits[-4:]


def repair_duplicate_snb_capital_transfer(db: Session) -> bool:
    """Remove the one known double-post and reverse its duplicated balance impact.

    Every identifying fact is checked before mutation. Once repaired, the duplicate
    count is no longer two, so subsequent service starts are no-ops.
    """
    entries = (
        db.query(JournalEntry)
        .filter(
            JournalEntry.related_reference == "account-transfer:1120:1130",
            JournalEntry.description == _SNB_CAPITAL_TRANSFER_DESCRIPTION,
        )
        .order_by(JournalEntry.id)
        .all()
    )
    if len(entries) != 2:
        return False

    keep, duplicate = entries
    if keep.user_id != duplicate.user_id or keep.transaction_date != duplicate.transaction_date:
        return False

    def balanced_amount(entry_id: int) -> tuple[Decimal, Decimal, int]:
        lines = db.query(JournalLine).filter(JournalLine.journal_entry_id == entry_id).all()
        return (
            sum((Decimal(line.debit) for line in lines), Decimal("0")),
            sum((Decimal(line.credit) for line in lines), Decimal("0")),
            len(lines),
        )

    if balanced_amount(keep.id) != (_TRANSFER_AMOUNT, _TRANSFER_AMOUNT, 2):
        return False
    if balanced_amount(duplicate.id) != (_TRANSFER_AMOUNT, _TRANSFER_AMOUNT, 2):
        return False

    bank_candidates = [
        account
        for account in db.query(BankAccount).filter(
            BankAccount.user_id == keep.user_id,
            BankAccount.bank_name.ilike("%SNB%"),
        ).all()
        if _last_four(account.account_identifier_normalized or account.account_identifier) == "2305"
    ]
    portfolio_candidates = (
        db.query(Portfolio)
        .join(Entity, Entity.id == Portfolio.entity_id)
        .join(Broker, Broker.id == Portfolio.broker_id)
        .filter(
            Entity.user_id == keep.user_id,
            Portfolio.name == "Saudi Stocks",
            Broker.name == "AlAhli Tadawul",
        )
        .all()
    )
    if len(bank_candidates) != 1 or len(portfolio_candidates) != 1:
        return False

    bank = bank_candidates[0]
    portfolio = portfolio_candidates[0]
    if Decimal(portfolio.cash_balance) < _TRANSFER_AMOUNT:
        return False

    imported = (
        db.query(ImportedOperation)
        .filter(
            ImportedOperation.posting_reference.in_(
                (f"transfer:{keep.id}", f"transfer:{duplicate.id}")
            )
        )
        .all()
    )
    if len(imported) > 1:
        return False

    bank.current_balance = Decimal(bank.current_balance) + _TRANSFER_AMOUNT
    portfolio.cash_balance = Decimal(portfolio.cash_balance) - _TRANSFER_AMOUNT

    if imported:
        operation = imported[0]
        operation.posting_reference = f"transfer:{keep.id}"
        keep.related_reference = f"account-transfer:imported:{operation.id}"

    db.query(JournalEntryDescriptionAudit).filter(
        JournalEntryDescriptionAudit.journal_entry_id == duplicate.id
    ).delete(synchronize_session=False)
    db.query(JournalLine).filter(
        JournalLine.journal_entry_id == duplicate.id
    ).delete(synchronize_session=False)
    db.delete(duplicate)
    db.commit()
    return True


def restore_statement_matched_snb_capital_transfer(db: Session) -> bool:
    """Restore the Nov 5 funding transfer established by both cash statements."""
    entry = (
        db.query(JournalEntry)
        .filter(
            JournalEntry.related_reference == "deposit-income:imported:2580",
            JournalEntry.description == _WADAIE_INCOME_DESCRIPTION,
        )
        .with_for_update()
        .one_or_none()
    )
    if entry is None or entry.transaction_date.date().isoformat() != "2026-11-05":
        return False

    owner_id = entry.user_id
    operation = db.get(ImportedOperation, 2580, with_for_update=True)
    if operation is not None and operation.batch.user_id != owner_id:
        return False
    if db.query(JournalEntry.id).filter(
        JournalEntry.user_id == owner_id,
        JournalEntry.id != entry.id,
        (JournalEntry.related_reference == "account-transfer:imported:2580")
        | JournalEntry.description.contains("20261105003252"),
    ).first() is not None:
        return False

    rows = (
        db.query(JournalLine, Account)
        .join(Account, JournalLine.account_id == Account.id)
        .filter(JournalLine.journal_entry_id == entry.id)
        .all()
    )
    if len(rows) != 2:
        return False
    brokerage = [
        line for line, account in rows
        if account.code == 1130 and line.debit == _TRANSFER_AMOUNT and line.credit == 0
    ]
    income = [
        line for line, account in rows
        if account.account_type == "REVENUE" and line.debit == 0 and line.credit == _TRANSFER_AMOUNT
    ]
    if len(brokerage) != 1 or len(income) != 1:
        return False

    bank_ledger = db.query(Account).filter(Account.code == 1120).one_or_none()
    bank_candidates = [
        bank for bank in db.query(BankAccount).filter(
            BankAccount.user_id == owner_id,
            BankAccount.currency_code == "SAR",
            BankAccount.bank_name.ilike("%SNB%"),
        ).with_for_update().all()
        if _last_four(bank.account_identifier_normalized or bank.account_identifier) == "2305"
    ]
    if bank_ledger is None or len(bank_candidates) != 1:
        return False

    bank_candidates[0].current_balance -= _TRANSFER_AMOUNT
    income[0].account_id = bank_ledger.id
    db.add(JournalEntryDescriptionAudit(
        journal_entry_id=entry.id,
        user_id=owner_id,
        previous_description=entry.description,
        new_description=_SNB_CAPITAL_TRANSFER_DESCRIPTION,
    ))
    entry.description = _SNB_CAPITAL_TRANSFER_DESCRIPTION
    entry.related_reference = "account-transfer:imported:2580"
    if operation is not None:
        operation.description = _SNB_CAPITAL_TRANSFER_DESCRIPTION
        operation.operation_type = "Transfer"
        operation.manual_operation_type = "Transfer"
        operation.posting_reference = f"transfer:{entry.id}"
    db.commit()
    return True


def reclassify_wadaie_bank_receipts_as_income(db: Session) -> bool:
    """Correct the two confirmed Nov 1 Wadaie receipts from transfers to income.

    The bank receipts are real, while their original transfer posting also reduced
    Wadaie's platform cash. Reclassifying the credit to Interest Income and restoring
    platform cash records the receipts as new return without reducing principal.
    Exact entry ids, ledger lines, amounts, sender text, and platform ownership guard
    this production repair and make repeat service starts no-ops.
    """
    interest_income = (
        db.query(Account)
        .filter(Account.name == "Interest Income", Account.is_active.is_(True))
        .one_or_none()
    )
    if interest_income is None:
        return False

    changed = False
    for entry_id, amount in _WADAIE_BANK_INCOME_ENTRIES.items():
        entry = db.query(JournalEntry).filter(
            JournalEntry.id == entry_id,
            JournalEntry.description.ilike("WADAIE ·%"),
            JournalEntry.related_reference == "account-transfer:1130:1120",
        ).one_or_none()
        if entry is None:
            continue

        lines = db.query(JournalLine).filter(JournalLine.journal_entry_id == entry.id).all()
        bank_line = next((line for line in lines if line.account.code == 1120 and Decimal(line.debit) == amount and Decimal(line.credit) == 0), None)
        platform_line = next((line for line in lines if line.account.code == 1130 and Decimal(line.debit) == 0 and Decimal(line.credit) == amount), None)
        if len(lines) != 2 or bank_line is None or platform_line is None:
            continue

        wadaie = db.query(InvestmentPlatform).filter(
            InvestmentPlatform.user_id == entry.user_id,
            InvestmentPlatform.code == "WADAIE",
            InvestmentPlatform.is_active.is_(True),
        ).one_or_none()
        if wadaie is None:
            continue

        operations = db.query(ImportedOperation).filter(
            ImportedOperation.posting_reference == f"transfer:{entry.id}",
            ImportedOperation.amount == amount,
        ).all()
        if len(operations) > 1:
            continue
        operation = operations[0] if operations else None
        if operation is not None and operation.batch.user_id != entry.user_id:
            continue

        platform_line.account_id = interest_income.id
        wadaie.cash_balance = Decimal(wadaie.cash_balance) + amount
        entry.related_reference = (
            f"deposit-income:imported:{operation.id}"
            if operation is not None
            else f"deposit-income:wadaie:{entry.id}"
        )
        if operation is not None:
            operation.operation_type = "Income"
            operation.manual_operation_type = "Income"
            operation.classification_key = operation.classification_key or operation_feedback_key(operation)
            operation.posting_reference = f"income:{entry.id}"
        changed = True

    if changed:
        db.commit()
    return changed


def match_snb_capital_november_statement(db: Session) -> bool:
    """Apply the reconciled Nov-2026 AlAhli statement to pending SMS drafts.

    This deliberately does not post anything. It only corrects the queue's
    type and cash amount, preserving the original SMS as evidence. Exact ids,
    sender text, reference tokens, pending status, and SAR currency make the
    repair safe and idempotent. The two sale fills and the SAR 100 funding are
    not included because they are no longer pending in the queue.
    """
    changed = False
    for operation_id, (operation_type, amount, evidence_token) in (
        _SNB_CAPITAL_NOVEMBER_STATEMENT_MATCHES.items()
    ):
        operation = db.get(ImportedOperation, operation_id)
        if operation is None or operation.status != "PENDING" or operation.posting_reference:
            continue
        evidence = f"{operation.description}\n{operation.source_text}"
        if "SNB-Capital" not in evidence or evidence_token not in evidence:
            continue
        desired_key = operation.classification_key or operation_feedback_key(operation)
        if (
            operation.operation_type == operation_type
            and operation.manual_operation_type == operation_type
            and Decimal(operation.amount or 0) == amount
            and operation.currency == "SAR"
            and operation.classification_key == desired_key
        ):
            continue
        operation.operation_type = operation_type
        operation.manual_operation_type = operation_type
        operation.classification_key = desired_key
        operation.amount = amount
        operation.currency = "SAR"
        changed = True

    if changed:
        db.commit()
    return changed


def backfill_snb_capital_november_sale_sms(db: Session) -> bool:
    """Restore the two Nov-11 SNB Capital sale fills omitted by the old parser.

    Google Messages contains a partial notification and a cumulative completion
    notification for the same order. The reconciled statement proves their two
    incremental cash effects are SAR 25.49 and SAR 76.44. The original message
    text is retained, and the rows remain pending; this function never posts them.
    """
    anchor = db.get(ImportedOperation, 2569)
    if anchor is None or "SNB-Capital" not in f"{anchor.description}\n{anchor.source_text}":
        return False
    batch = db.get(ImportBatch, anchor.batch_id)
    if batch is None:
        return False

    changed = False
    for amount, body in _SNB_CAPITAL_NOVEMBER_SALE_SMS:
        partial = "تنفيذ جزئي" in body
        query = db.query(ImportedOperation).filter(
            ImportedOperation.batch_id == batch.id,
            ImportedOperation.description.contains("012611110001106"),
        )
        query = query.filter(
            ImportedOperation.description.contains("تنفيذ جزئي")
            if partial
            else ~ImportedOperation.description.contains("تنفيذ جزئي")
        )
        if query.first() is not None:
            continue
        description = f"SNB-Capital · {body}"
        db.add(ImportedOperation(
            batch_id=batch.id,
            operation_type="Trade",
            manual_operation_type="Trade",
            classification_key=classification_feedback_key("SNB-Capital", body),
            description=description,
            amount=amount,
            currency="SAR",
            transaction_date="2026-11-11T10:10+03:00",
            confidence=96,
            source_text=f"2026-11-11T10:10+03:00 | SNB-Capital | BROKERAGE | {body}",
            status="PENDING",
        ))
        changed = True

    if changed:
        db.commit()
    return changed


def prefer_phone_synced_snb_capital_sale_sms(db: Session) -> bool:
    """Keep the phone-synced sale evidence and retire temporary backfill rows.

    The parser fix caused the phone to sync the originals immediately after the
    guarded backfill was created. Exact production ids, order reference, status,
    and confidence distinguish the temporary rows from the phone evidence.
    """
    changed = False
    for operation_id in (2863, 2864):
        operation = db.get(ImportedOperation, operation_id)
        if (
            operation is not None
            and operation.status == "PENDING"
            and operation.confidence == 96
            and "012611110001106" in operation.description
        ):
            operation.status = "IGNORED"
            changed = True

    originals = {
        2865: Decimal("25.49"),
        2866: Decimal("76.44"),
    }
    for operation_id, amount in originals.items():
        operation = db.get(ImportedOperation, operation_id)
        if (
            operation is None
            or operation.status != "PENDING"
            or operation.confidence != 84
            or "012611110001106" not in operation.description
        ):
            continue
        if (
            operation.operation_type != "Trade"
            or operation.manual_operation_type != "Trade"
            or Decimal(operation.amount or 0) != amount
        ):
            operation.operation_type = "Trade"
            operation.manual_operation_type = "Trade"
            operation.classification_key = operation.classification_key or operation_feedback_key(operation)
            operation.amount = amount
            operation.currency = "SAR"
            changed = True

    if changed:
        db.commit()
    return changed


def post_snb_capital_november_statement(db: Session) -> bool:
    """Post the reconciled AlAhli Tadawul November statement exactly once.

    The plan is deliberately tied to the verified queue rows and to the single
    Saudi Stocks portfolio at AlAhli Tadawul.  Rows for the owner's other AlAhli
    investment account are intentionally outside the plan.
    """
    operation_ids = [item[0] for item in _SNB_CAPITAL_NOVEMBER_POSTING_PLAN]
    operations = {
        item.id: item
        for item in (
            db.query(ImportedOperation)
            .join(ImportBatch)
            .filter(ImportedOperation.id.in_(operation_ids))
            .all()
        )
    }
    if set(operations) != set(operation_ids):
        return False

    user_ids = {item.batch.user_id for item in operations.values()}
    if len(user_ids) != 1:
        return False
    user_id = user_ids.pop()

    portfolio = (
        db.query(Portfolio)
        .join(Entity, Entity.id == Portfolio.entity_id)
        .join(Broker, Broker.id == Portfolio.broker_id)
        .filter(
            Entity.user_id == user_id,
            Portfolio.name == "Saudi Stocks",
            Broker.name == "AlAhli Tadawul",
        )
        .one_or_none()
    )
    if portfolio is None or portfolio.broker_id is None:
        return False

    bank_candidates = [
        account
        for account in db.query(BankAccount).filter(
            BankAccount.user_id == user_id,
            BankAccount.bank_name.ilike("%SNB%"),
        ).all()
        if _last_four(account.account_identifier_normalized or account.account_identifier) == "2305"
    ]
    if len(bank_candidates) != 1:
        return False
    source_bank = bank_candidates[0]

    symbols = {item[2] for item in _SNB_CAPITAL_NOVEMBER_POSTING_PLAN if item[2]}
    securities = {
        item.symbol: item
        for item in db.query(Security).filter(Security.symbol.in_(symbols)).all()
    }
    catalog = {item.symbol: item for item in SAUDI_SECURITY_CATALOG if item.symbol in symbols}
    if set(catalog) != symbols:
        return False
    for symbol in symbols - set(securities):
        item = catalog[symbol]
        security = Security(
            symbol=item.symbol,
            market_symbol=item.market_symbol,
            name=item.name_en or item.name,
            security_type=item.security_type,
            exchange="SAUDI_EXCHANGE",
            currency_code="SAR",
            is_active=True,
        )
        db.add(security)
        db.flush()
        securities[symbol] = security

    # Refuse to post if any pending row no longer matches the reconciled cash
    # effect or its original SNB Capital evidence. Confirmed rows are safe skips.
    for operation_id, kind, _symbol, quantity, price, fee_or_amount in _SNB_CAPITAL_NOVEMBER_POSTING_PLAN:
        operation = operations[operation_id]
        if operation.status == "CONFIRMED" and operation.posting_reference:
            continue
        if operation.status != "PENDING" or operation.posting_reference:
            return False
        evidence = f"{operation.description}\n{operation.source_text}"
        if "SNB-Capital" not in evidence:
            return False
        expected = fee_or_amount
        if kind == "BUY":
            expected = quantity * price + fee_or_amount
        elif kind == "SELL":
            expected = quantity * price - fee_or_amount
        if Decimal(operation.amount or 0) != expected.quantize(Decimal("0.01")):
            return False

    changed = False
    for operation_id, kind, symbol, quantity, price, fee_or_amount in _SNB_CAPITAL_NOVEMBER_POSTING_PLAN:
        operation = operations[operation_id]
        if operation.status == "CONFIRMED" and operation.posting_reference:
            continue

        raw_date = (operation.transaction_date or "2026-11-01").replace("Z", "+00:00")
        trade_date = datetime.fromisoformat(raw_date)
        if trade_date.tzinfo is None:
            trade_date = trade_date.replace(tzinfo=UTC)

        if kind == "BUY":
            result = BuyStockService(db, user_id).buy(
                portfolio_id=portfolio.id,
                broker_id=portfolio.broker_id,
                security_id=securities[symbol].id,
                quantity=quantity,
                price=price,
                commission=fee_or_amount,
                trade_date=trade_date,
            )
            trade = result["trade"]
            entry = result["journal_entry"]
            operation.matched_entity_type = "trade"
            operation.matched_entity_id = trade.id
            operation.posting_reference = f"trade:{trade.id}"
        elif kind == "SELL":
            result = SellStockService(db, user_id).sell(
                portfolio_id=portfolio.id,
                broker_id=portfolio.broker_id,
                security_id=securities[symbol].id,
                quantity=quantity,
                price=price,
                commission=fee_or_amount,
                trade_date=trade_date,
            )
            trade = result["trade"]
            entry = result["journal_entry"]
            operation.matched_entity_type = "trade"
            operation.matched_entity_id = trade.id
            operation.posting_reference = f"trade:{trade.id}"
        elif kind == "TRANSFER":
            entry = AddCashService(db, user_id).execute(AddCashRequest(
                portfolio_id=portfolio.id,
                source_bank_account_id=source_bank.id,
                amount=fee_or_amount,
                transaction_date=trade_date,
                description=operation.description[:255],
            ))
            operation.matched_entity_type = "journal_entry"
            operation.matched_entity_id = entry.id
            operation.posting_reference = f"transfer:{entry.id}"
        else:
            resolver = AccountResolver(db)
            entry = LedgerService(db).post(
                user_id=user_id,
                description=operation.description[:255],
                transaction_date=trade_date,
                related_reference=f"imported-operation:{operation.id}",
                lines=[
                    JournalLineInput(
                        account_id=resolver.get_brokerage_cash_account().id,
                        debit=fee_or_amount,
                        credit=Decimal("0.00"),
                    ),
                    JournalLineInput(
                        account_id=resolver.get_dividend_income_account().id,
                        debit=Decimal("0.00"),
                        credit=fee_or_amount,
                    ),
                ],
            )
            portfolio.cash_balance = Decimal(portfolio.cash_balance) + fee_or_amount
            operation.matched_entity_type = "journal_entry"
            operation.matched_entity_id = entry.id
            operation.posting_reference = f"income:{entry.id}"

        entry.related_reference = f"imported-operation:{operation.id}"
        operation.status = "CONFIRMED"
        operation.posted_at = datetime.now(UTC)
        db.commit()
        changed = True

    return changed


def post_confirmed_abyan_us_november_calls(db: Session) -> bool:
    """Post only the two statement-confirmed Abyan US covered calls.

    Each row is tied to its exact imported-operation id, option symbol, SMS
    amount, USD currency, and the owner's single Abyan US portfolio.  Already
    posted rows are safe no-ops.  Other Abyan rows - especially UUUU, points
    conversions, and the destination-less withdrawal - remain pending.
    """
    operation_ids = [item[0] for item in _ABYAN_US_NOVEMBER_CONFIRMED_CALLS]
    operations = {
        item.id: item
        for item in (
            db.query(ImportedOperation)
            .join(ImportBatch)
            .filter(ImportedOperation.id.in_(operation_ids))
            .all()
        )
    }
    if set(operations) != set(operation_ids):
        return False

    user_ids = {item.batch.user_id for item in operations.values()}
    if len(user_ids) != 1:
        return False
    user_id = user_ids.pop()

    portfolio = (
        db.query(Portfolio)
        .join(Entity, Entity.id == Portfolio.entity_id)
        .join(Broker, Broker.id == Portfolio.broker_id)
        .filter(
            Entity.user_id == user_id,
            Portfolio.name == "Abyan US Portfolio",
            Broker.name == "Abyan Trading",
        )
        .one_or_none()
    )
    if portfolio is None or portfolio.broker_id is None:
        return False

    symbols = {item[1] for item in _ABYAN_US_NOVEMBER_CONFIRMED_CALLS}
    securities = {
        item.symbol: item
        for item in db.query(Security).filter(Security.symbol.in_(symbols)).all()
    }
    if set(securities) != symbols:
        return False

    for operation_id, symbol, quantity, price, _commission in _ABYAN_US_NOVEMBER_CONFIRMED_CALLS:
        operation = operations[operation_id]
        if operation.status == "CONFIRMED" and operation.posting_reference:
            continue
        if operation.status != "PENDING" or operation.posting_reference:
            return False
        evidence = f"{operation.description}\n{operation.source_text}"
        expected_amount = quantity * price * Decimal("100")
        if (
            symbol not in evidence
            or "Your sell order for" not in evidence
            or "sell" not in evidence.lower()
            or (operation.currency or "").upper() != "USD"
            or Decimal(operation.amount or 0) != expected_amount
        ):
            return False

    changed = False
    for operation_id, symbol, quantity, price, commission in _ABYAN_US_NOVEMBER_CONFIRMED_CALLS:
        operation = operations[operation_id]
        if operation.status == "CONFIRMED" and operation.posting_reference:
            continue

        raw_date = (operation.transaction_date or "2026-11-01").replace("Z", "+00:00")
        trade_date = datetime.fromisoformat(raw_date)
        if trade_date.tzinfo is None:
            trade_date = trade_date.replace(tzinfo=UTC)

        try:
            result = SellStockService(db, user_id).sell(
                portfolio_id=portfolio.id,
                broker_id=portfolio.broker_id,
                security_id=securities[symbol].id,
                quantity=quantity,
                price=price,
                commission=commission,
                trade_date=trade_date,
            )
        except ValueError as exc:
            db.rollback()
            print(
                f"Skipped confirmed Abyan operation {operation_id} ({symbol}): {exc}",
                flush=True,
            )
            continue

        trade = result["trade"]
        entry = result["journal_entry"]
        entry.related_reference = f"imported-operation:{operation.id}"
        operation.operation_type = "Trade"
        operation.manual_operation_type = "Trade"
        operation.matched_entity_type = "trade"
        operation.matched_entity_id = trade.id
        operation.posting_reference = f"trade:{trade.id}"
        operation.status = "CONFIRMED"
        operation.posted_at = datetime.now(UTC)
        db.commit()
        changed = True

    return changed


def post_abyan_zeta_sale_and_expiration(db: Session) -> bool:
    """Apply the reviewed November sale and zero-value expiration together."""
    symbol = "ZETA261113C00036500"
    operation = (
        db.query(ImportedOperation).filter_by(id=1925)
        .with_for_update(of=ImportedOperation).one_or_none()
    )
    if operation is None or operation.status != "PENDING" or operation.posting_reference:
        return False
    if (
        operation.currency != "USD"
        or Decimal(operation.amount or 0) not in {Decimal("0.60"), Decimal("60")}
        or operation.transaction_date != "2026-11-09T14:33+00:00"
        or f"Abyan Trade | BROKER | Your sell order for {symbol} is now 'Filled' at a price of 0.6000 USD with quantity 1."
        not in (operation.source_text or "")
    ):
        return False

    user_id = operation.batch.user_id
    portfolio = (
        db.query(Portfolio).join(Entity, Entity.id == Portfolio.entity_id)
        .join(Broker, Broker.id == Portfolio.broker_id)
        .filter(Entity.user_id == user_id, Portfolio.name == "Abyan US Portfolio", Broker.name == "Abyan Trading")
        .with_for_update(of=Portfolio).one_or_none()
    )
    if portfolio is None or portfolio.base_currency.code != "USD":
        return False
    security = db.query(Security).filter_by(symbol=symbol).one_or_none()
    if security is None:
        security = Security(symbol=symbol, name="ZETA 2026-11-13 36.5 Call", security_type="OPTION", currency_code="USD")
        db.add(security)
        db.flush()
    elif security.security_type != "OPTION" or security.currency_code != "USD" or db.query(Trade.id).filter_by(
        portfolio_id=portfolio.id, security_id=security.id
    ).first():
        return False

    result = SellStockService(db, user_id).sell(
        portfolio.id, portfolio.broker_id, security.id, Decimal("1"), Decimal("0.60"), Decimal("2.46"),
        datetime.fromisoformat(operation.transaction_date), auto_commit=False,
    )
    expiry = BuyStockService(db, user_id).buy(
        portfolio.id, portfolio.broker_id, security.id, Decimal("1"), Decimal("0"), Decimal("0"),
        datetime(2026, 11, 13, 21, tzinfo=UTC), auto_commit=False, expired_short_option=True,
    )
    result["journal_entry"].related_reference = f"imported-operation:{operation.id}"
    expiry["journal_entry"].related_reference = f"option-expiration:{operation.id}"
    operation.amount = Decimal("60.00")
    operation.status = "CONFIRMED"
    operation.matched_entity_type = "trade"
    operation.matched_entity_id = result["trade"].id
    operation.posting_reference = f"trade:{result['trade'].id}"
    operation.posted_at = datetime.now(UTC)
    db.commit()
    return True
