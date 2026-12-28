from sqlalchemy.orm import Session
from sqlalchemy import func

from app.accounting.schemas.transfer import (
    TransferRequest,
)
from app.accounting.services.account_resolver import (
    AccountResolver,
)
from app.accounting.services.funds_transfer_service import (
    FundsTransferService,
)
from app.accounting.models import BankAccount, JournalEntry, JournalLine
from app.investing.models.investment_platform import InvestmentPlatform
from app.investing.services.portfolio_service import PortfolioService
from app.core.balance_policy import has_insufficient_balance
from app.document_imports.models import ImportBatch, ImportedOperation


class TransferService:
    def __init__(self, db: Session, user_id: int = 1):
        self.db = db
        self.account_resolver = AccountResolver(db)
        self.funds_transfer_service = (
            FundsTransferService(db, user_id)
        )

    def execute(
        self,
        request: TransferRequest,
        *,
        auto_commit: bool = True,
    ):
        closed_source = request.closed_source_last4
        closed_destination = request.closed_destination_last4
        closed_account_transfer = closed_source is not None or closed_destination is not None
        description = request.description
        if closed_account_transfer and request.imported_operation_id is None and not request.statement_reference:
            raise ValueError("أدخل مرجع الحوالة من كشف الحساب.")
        if closed_source is not None:
            if (
                request.from_account_code != 3150
                or request.to_account_code != 1120
                or request.from_bank_account_id is not None
                or request.from_portfolio_id is not None
                or request.from_investment_platform_id is not None
            ):
                raise ValueError("التحويل من حساب مغلق يتطلب حسابًا بنكيًا مستلمًا ورصيدًا افتتاحيًا كمصدر للتسوية.")
            description = f"Closed account ••••{closed_source} · {description}"[:255]
        if closed_destination is not None:
            if (
                request.from_account_code != 1120
                or request.to_account_code != 3150
                or request.to_bank_account_id is not None
                or request.to_portfolio_id is not None
                or request.to_investment_platform_id is not None
            ):
                raise ValueError("التحويل إلى حساب مغلق يتطلب حسابًا بنكيًا مصدرًا ورصيدًا افتتاحيًا مقابلًا للتسوية.")
            description = f"To closed account ••••{closed_destination} · {description}"[:255]

        related_reference = (
            f"account-transfer:imported:{request.imported_operation_id}"
            if request.imported_operation_id is not None
            else f"account-transfer:{request.from_account_code}:{request.to_account_code}"
        )
        if request.imported_operation_id is not None:
            if closed_account_transfer:
                operation = (
                    self.db.query(ImportedOperation)
                    .join(ImportBatch)
                    .filter(
                        ImportedOperation.id == request.imported_operation_id,
                        ImportBatch.user_id == self.funds_transfer_service.user_id,
                    )
                    .with_for_update(of=ImportedOperation)
                    .first()
                )
                if operation is None:
                    raise ValueError("لم يتم العثور على العملية المستوردة.")
            existing = self.db.query(JournalEntry).filter(
                JournalEntry.user_id == self.funds_transfer_service.user_id,
                JournalEntry.related_reference == related_reference,
            ).first()
            if existing is not None:
                return existing
            if closed_account_transfer and operation.status != "PENDING":
                raise ValueError("العملية المستوردة ليست بانتظار الترحيل.")

        from_account = (
            self.account_resolver.get_by_code(
                request.from_account_code,
            )
        )

        to_account = (
            self.account_resolver.get_by_code(
                request.to_account_code,
            )
        )
        from_bank = None
        to_bank = None
        from_platform = None
        to_platform = None
        from_portfolio = None
        to_portfolio = None
        if request.from_account_code == 1120:
            if request.from_bank_account_id is None:
                raise ValueError("اختر الحساب البنكي المصدر.")
            source = self.db.query(BankAccount).filter(
                BankAccount.id == request.from_bank_account_id,
                BankAccount.user_id == self.funds_transfer_service.user_id,
            )
            from_bank = (source.with_for_update() if closed_account_transfer else source).first()
            if from_bank is None:
                raise ValueError("لم يتم العثور على الحساب البنكي المصدر.")
        if request.to_account_code == 1120:
            if request.to_bank_account_id is None:
                raise ValueError("اختر الحساب البنكي الوجهة.")
            destination = self.db.query(BankAccount).filter(
                BankAccount.id == request.to_bank_account_id,
                BankAccount.user_id == self.funds_transfer_service.user_id,
            )
            to_bank = (destination.with_for_update() if closed_account_transfer else destination).first()
            if to_bank is None:
                raise ValueError("لم يتم العثور على الحساب البنكي الوجهة.")
        if closed_account_transfer and request.statement_reference:
            bank = from_bank or to_bank
            statement_reference = f"account-transfer:closed-statement:{bank.id}:{request.statement_reference.upper()}"
            existing = self.db.query(JournalEntry).filter(
                JournalEntry.user_id == self.funds_transfer_service.user_id,
                JournalEntry.related_reference == statement_reference,
            ).first()
            if existing is not None:
                return existing
            if request.imported_operation_id is None:
                related_reference = statement_reference
        if from_bank and has_insufficient_balance(from_bank.current_balance, request.amount):
            raise ValueError("لا يحتوي الحساب البنكي المصدر على رصيد كافٍ.")
        if request.from_investment_platform_id is not None:
            if request.from_account_code != 1130:
                raise ValueError("يجب أن يستخدم رصيد المنصة حساب نقد الوسطاء والمنصات.")
            from_platform = self.db.query(InvestmentPlatform).filter(
                InvestmentPlatform.id == request.from_investment_platform_id,
                InvestmentPlatform.user_id == self.funds_transfer_service.user_id,
                InvestmentPlatform.is_active.is_(True),
            ).with_for_update().first()
            if from_platform is None:
                raise ValueError("لم يتم العثور على منصة التحويل المصدر.")
            if has_insufficient_balance(from_platform.cash_balance, request.amount):
                raise ValueError("لا يحتوي رصيد المنصة المصدر على مبلغ كافٍ.")
        if request.to_investment_platform_id is not None:
            if request.to_account_code != 1130:
                raise ValueError("يجب أن يستخدم رصيد المنصة حساب نقد الوسطاء والمنصات.")
            to_platform = self.db.query(InvestmentPlatform).filter(
                InvestmentPlatform.id == request.to_investment_platform_id,
                InvestmentPlatform.user_id == self.funds_transfer_service.user_id,
                InvestmentPlatform.is_active.is_(True),
            ).with_for_update().first()
            if to_platform is None:
                raise ValueError("لم يتم العثور على منصة التحويل الوجهة.")
        if request.from_portfolio_id is not None:
            if request.from_account_code != 1130:
                raise ValueError("يجب أن يستخدم رصيد المحفظة حساب نقد الوسطاء.")
            from_portfolio = PortfolioService(self.db).get(
                request.from_portfolio_id,
                self.funds_transfer_service.user_id,
            )
            if has_insufficient_balance(from_portfolio.cash_balance, request.amount):
                raise ValueError("لا يحتوي رصيد المحفظة المصدر على مبلغ كافٍ.")
        if request.to_portfolio_id is not None:
            if request.to_account_code != 1130:
                raise ValueError("يجب أن يستخدم رصيد المحفظة حساب نقد الوسطاء.")
            to_portfolio = PortfolioService(self.db).get(
                request.to_portfolio_id,
                self.funds_transfer_service.user_id,
            )
        if (from_platform and from_portfolio) or (to_platform and to_portfolio):
            raise ValueError("اختر منصة أو محفظة واحدة لكل طرف من التحويل.")
        if from_platform and to_platform and from_platform.id == to_platform.id:
            raise ValueError("يجب أن تختلف منصة التحويل المصدر عن الوجهة.")
        if from_portfolio and to_portfolio and from_portfolio.id == to_portfolio.id:
            raise ValueError("يجب أن تختلف محفظة التحويل المصدرة عن الوجهة.")
        if from_platform and to_bank and from_platform.currency_code != to_bank.currency_code:
            raise ValueError("تتطلب عملية التحويل تطابق عملة المنصة والحساب البنكي.")
        if from_bank and to_platform and from_bank.currency_code != to_platform.currency_code:
            raise ValueError("تتطلب عملية التحويل تطابق عملة الحساب البنكي والمنصة.")
        if from_portfolio and to_bank and from_portfolio.base_currency.code != to_bank.currency_code:
            raise ValueError("تتطلب عملية التحويل تطابق عملة المحفظة والحساب البنكي.")
        if from_bank and to_portfolio and from_bank.currency_code != to_portfolio.base_currency.code:
            raise ValueError("تتطلب عملية التحويل تطابق عملة الحساب البنكي والمحفظة.")
        if from_bank and to_bank:
            if from_bank.id == to_bank.id:
                raise ValueError("يجب أن يختلف الحساب البنكي المصدر عن الوجهة.")
            if from_bank.currency_code != to_bank.currency_code:
                raise ValueError("تتطلب التحويلات البنكية المباشرة تطابق العملات.")
        if closed_source is None and request.from_account_code != 1120 and from_platform is None and from_portfolio is None:
            available = self.db.query(func.coalesce(func.sum(JournalLine.debit - JournalLine.credit), 0)).join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id).filter(JournalEntry.user_id == self.funds_transfer_service.user_id, JournalLine.account_id == from_account.id).scalar()
            if has_insufficient_balance(available, request.amount):
                raise ValueError("لا يحتوي الحساب المصدر على رصيد كافٍ.")

        entry = self.funds_transfer_service.execute(
            from_account_id=from_account.id,
            to_account_id=to_account.id,
            amount=request.amount,
            description=description,
            transaction_date=request.transaction_date,
            related_reference=related_reference,
            auto_commit=False,
        )
        if from_bank:
            from_bank.current_balance -= request.amount
        if to_bank:
            to_bank.current_balance += request.amount
        if from_platform:
            from_platform.cash_balance -= request.amount
        if to_platform:
            to_platform.cash_balance += request.amount
        if from_portfolio:
            from_portfolio.cash_balance -= request.amount
        if to_portfolio:
            to_portfolio.cash_balance += request.amount
        if auto_commit:
            self.db.commit()
        return entry
