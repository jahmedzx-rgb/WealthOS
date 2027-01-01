from datetime import date, datetime
from decimal import Decimal
import pytest

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import app.database.model_registry  # noqa: F401
from app.accounting.models import Account, JournalEntry, JournalLine
from app.accounting.models.credit_card_account import CreditCardAccount
from app.accounting.services.card_statement_service import SAUDI
from app.core.models.user import User
from app.database.base import Base
from app.document_imports.models import ImportBatch, ImportedOperation
from app.document_imports.posted_reconciliation import PostedQueueMatchRequest, VerifiedQueueLink, reconcile_posted_queue


def test_queue_links_only_verified_owner_operations_without_posting():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all([User(id=1, email="owner@example.com", full_name="Owner"),
                    User(id=2, email="other@example.com", full_name="Other")])
        batch = ImportBatch(user_id=1, filename="Messages", file_size=0)
        other_batch = ImportBatch(user_id=2, filename="Messages", file_size=0)
        liability = Account(code=2110, name="Cards", account_type="LIABILITY", normal_balance="CREDIT")
        db.add_all([batch, other_batch, liability])
        db.flush()
        for card_id, bank, last4 in [(1, "SNB", "1170"), (2, "ENBD", "2750")]:
            db.add(CreditCardAccount(id=card_id, user_id=1, issuer_bank=bank, card_name=last4,
                                     last4=last4, currency_code="SAR", credit_limit=10000))

        def draft(id, batch_id, description, day="2026-01-10"):
            row = ImportedOperation(id=id, batch_id=batch_id, operation_type="Card payment", amount=Decimal("2000"),
                                    currency="SAR", transaction_date=day, description=description,
                                    source_text=description, confidence=100)
            db.add(row)
            return row

        source_text = "SNB · سداد فاتورة بطاقة ائتمانية **1170 مبلغ 2000 SAR مفوتر 125"
        source = draft(11, batch.id, source_text)
        receipt = draft(12, batch.id, "EmiratesNBD · بطاقة ائتمانية: تأكيد السداد بطاقة: XX2750 مبلغ 2000 SAR في: 11-01-2026", "2026-01-12")
        wrong_biller = draft(13, batch.id, source_text.replace("125", "126"))
        linked_source = draft(14, batch.id, "Matching import reference")
        other_owner = draft(15, other_batch.id, source_text)
        pending = draft(16, batch.id, "Unrelated payment for 2000 SAR")
        auth = draft(17, batch.id, source_text + " · One Time Password Code: 123456")
        service_name = draft(18, batch.id, "SNB · سداد فاتورة Emirates NBD Payments من بطاقة Visa (1170) مبلغ 2000 SAR")
        purchase = draft(19, batch.id, "EmiratesNBD · شراء بطاقة نقاط بيع\rبطاقة: فيزا الائتمانية XX2750\rلدى: LULU HYPER YANBU")
        purchase.amount = Decimal("205.46")
        unrelated_shop = draft(20, batch.id, "EmiratesNBD · شراء بطاقة نقاط بيع\rبطاقة: فيزا الائتمانية XX2750\rلدى: LULU HYPER PLAZA")
        unrelated_shop.amount = purchase.amount
        stamp = datetime(2026, 1, 10, 12, tzinfo=SAUDI)
        sadad = JournalEntry(user_id=1, description="SADAD confirmed receipt 2026-01-11",
                             transaction_date=stamp, related_reference="credit-card-sadad:1:2")
        imported = JournalEntry(user_id=1, description="Transfer", transaction_date=stamp,
                                related_reference="account-transfer:imported:14")
        statement_purchase = JournalEntry(user_id=1, transaction_date=stamp, related_reference="credit-card-expense:2",
                                         description="LULU HYPER YANBU YANBU SAU · Statement card •• 2750 · bank posting 2026-01-12")
        db.add_all([sadad, imported, statement_purchase])
        db.flush()
        db.add_all([JournalLine(journal_entry_id=sadad.id, account_id=liability.id, debit=2000, credit=0),
                    JournalLine(journal_entry_id=sadad.id, account_id=liability.id, debit=0, credit=2000),
                    JournalLine(journal_entry_id=statement_purchase.id, account_id=liability.id, debit=0, credit=purchase.amount)])
        db.commit()
        request = PostedQueueMatchRequest(date_from=date(2026, 1, 1), date_to=date(2026, 11, 30))
        assert reconcile_posted_queue(db, 1, request) == {
            "pending": 9, "matched": 5, "linked": 0, "emirates_sadad": 3, "emirates_journals": 1,
            "emirates_linked_journals": 0, "emirates_total_journals": 1,
            "emirates_purchases": 1,
        }
        apply = request.model_copy(update={"preview": False})
        assert reconcile_posted_queue(db, 1, apply) == {
            "pending": 4, "matched": 5, "linked": 5, "emirates_sadad": 3, "emirates_journals": 1,
            "emirates_linked_journals": 1, "emirates_total_journals": 1,
            "emirates_purchases": 1,
        }
        assert source.matched_entity_id == receipt.matched_entity_id == service_name.matched_entity_id == sadad.id
        assert linked_source.matched_entity_id == imported.id
        assert purchase.matched_entity_id == statement_purchase.id
        assert all(row.status == "PENDING" for row in (wrong_biller, other_owner, pending, auth, unrelated_shop))
        assert db.query(JournalEntry).count() == 3
        assert reconcile_posted_queue(db, 1, apply)["linked"] == 0

        bank_payment = JournalEntry(user_id=1, transaction_date=stamp, related_reference="credit-card-payment:2",
                                    description="SADAD · D360 •• 6042 to •• 2750 · confirmed receipt 2026-01-12")
        jazira_payment = JournalEntry(user_id=1, transaction_date=stamp, related_reference="credit-card-payment:2",
                                      description="SADAD · ajb •• 7001 to •• 2750 · confirmed receipt 2026-01-13")
        db.add_all([bank_payment, jazira_payment])
        db.flush()
        db.add_all([JournalLine(journal_entry_id=bank_payment.id, account_id=liability.id, debit=2000, credit=0),
                    JournalLine(journal_entry_id=jazira_payment.id, account_id=liability.id, debit=2000, credit=0)])
        bank_notice = draft(21, batch.id, "D360 Bank · سداد:فاتورة مبلغ: SAR 2,000.00 جهة: مدفوعات بنك الإمارات دبي الوطني")
        jazira_notice = draft(22, batch.id, "Jazira Bank · سداد فاتورة من: 7001 مبلغ: SAR 2000.00 مفوتر: 125")
        wrong_account = draft(23, batch.id, "Jazira Bank · سداد فاتورة من: 7100 مبلغ: SAR 2000.00 مفوتر: 125")
        wrong_amount = draft(24, batch.id, "D360 Bank · سداد:فاتورة مبلغ: SAR 200 جهة: مدفوعات بنك الإمارات دبي الوطني")
        later_receipt = draft(25, batch.id, "EmiratesNBD · بطاقة ائتمانية: تأكيد السداد بطاقة: XX2750 مبلغ 2000 SAR\nفي: 12-01-2026", "2026-01-13")
        db.commit()
        bank_result = reconcile_posted_queue(db, 1, apply)
        assert bank_result["linked"] == 3
        assert bank_result["emirates_linked_journals"] == 3
        assert bank_notice.matched_entity_id == later_receipt.matched_entity_id == bank_payment.id
        assert jazira_notice.matched_entity_id == jazira_payment.id
        assert wrong_account.status == wrong_amount.status == "PENDING"
        assert db.query(JournalEntry).count() == 5

        statement_sadad = JournalEntry(
            user_id=1, transaction_date=datetime(2026, 1, 16, 12, tzinfo=SAUDI),
            related_reference="credit-card-sadad:1:2",
            description="SADAD · SNB 1170 to ENBD 2750 · confirmed receipt 2026-01-16",
        )
        db.add(statement_sadad)
        db.flush()
        db.add(JournalLine(journal_entry_id=statement_sadad.id, account_id=liability.id, debit=2000, credit=0))
        before_posting = draft(26, batch.id, source_text, "2026-01-15")
        after_credit = draft(27, batch.id, "EmiratesNBD · بطاقة ائتمانية: تأكيد السداد بطاقة: XX2750 مبلغ 2000 SAR\nفي: 17-01-2026", "2026-01-17")
        late_source = draft(28, batch.id, source_text, "2026-01-17")
        wrong_card = draft(29, batch.id, source_text.replace("1170", "5782"), "2026-01-15")
        db.commit()
        assert reconcile_posted_queue(db, 1, apply)["linked"] == 2
        assert before_posting.matched_entity_id == after_credit.matched_entity_id == statement_sadad.id
        assert late_source.status == wrong_card.status == "PENDING"
        assert db.query(JournalEntry).count() == 6

        verified = draft(30, batch.id, "EmiratesNBD · شراء بطاقة نقاط بيع بطاقة: XX2750 لدى: LULU HYPER YANBU")
        verified.amount = purchase.amount
        foreign = draft(31, other_batch.id, verified.description)
        foreign.amount = verified.amount
        db.commit()
        chosen = request.model_copy(update={"verified_links": [VerifiedQueueLink(
            operation_id=verified.id, journal_id=statement_purchase.id)]})
        assert reconcile_posted_queue(db, 1, chosen)["matched"] == 1
        assert verified.status == "PENDING"
        with pytest.raises(ValueError):
            reconcile_posted_queue(db, 1, chosen.model_copy(update={
                "verified_links": [VerifiedQueueLink(operation_id=foreign.id, journal_id=statement_purchase.id)],
            }))
        assert reconcile_posted_queue(db, 1, chosen.model_copy(update={"preview": False}))["linked"] == 1
        assert verified.matched_entity_id == statement_purchase.id
        assert foreign.status == "PENDING"
        assert db.query(JournalEntry).count() == 6

        snb_purchase = JournalEntry(user_id=1, transaction_date=stamp, related_reference="credit-card-expense:1",
                                    description="MADA LOC PURCH Daily Food Co-305 · Statement card •• 1170 · bank posting 2026-01-12")
        db.add(snb_purchase)
        db.flush()
        db.add(JournalLine(journal_entry_id=snb_purchase.id, account_id=liability.id, debit=0, credit=16))
        notice = "SNB-AlAhli · شراء-POS\nبـ16.00 SAR\nمن Daily Foo\nإئتمانية **1170 (Mada Pay)"
        exact = draft(32, batch.id, notice)
        other_merchant = draft(33, batch.id, notice.replace("Daily Foo", "Daily Pharmacy"))
        other_card = draft(34, batch.id, notice.replace("1170", "5782"))
        refused = draft(35, batch.id, notice + "\nمرفوضة")
        for operation in (exact, other_merchant, other_card, refused):
            operation.operation_type = "Expense"
            operation.amount = Decimal("16")
        db.commit()
        assert reconcile_posted_queue(db, 1, request)["matched"] == 1
        assert reconcile_posted_queue(db, 1, apply)["linked"] == 1
        assert exact.matched_entity_id == snb_purchase.id
        assert all(row.status == "PENDING" for row in (other_merchant, other_card, refused))
        assert db.query(JournalEntry).count() == 7
