from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from starlette.requests import Request

import app.database.model_registry  # noqa: F401
from app.api.v1.mobile_bridge import (
    _effective_sender_allowlist,
    _owner_aware_operation_type,
    claim_pairing,
    create_pairing,
    ingest_messages,
    list_devices,
    purge_sensitive_authentication_messages,
    reclassify_pending_outgoing_transfers,
    refresh_incomplete_mobile_operations,
    reparse_unlinked_mobile_messages,
)
from app.accounting.models.bank_account import BankAccount
from app.core.models.user import User
from app.database.base import Base
from app.document_imports.models import ImportBatch, ImportedOperation
from app.mobile_bridge.models import MobileDevice, MobileMessage
from app.mobile_bridge.parser import (
    amount_from_evidence,
    is_informational_message,
    is_sensitive_authentication_message,
    parse_financial_message,
)
from app.mobile_bridge.schemas import MobileMessageBatch, MobileMessageInput, PairingClaim, PairingCreate
from app.mobile_bridge.senders import canonical_sender, sender_category, sender_is_allowed


def make_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def request():
    return Request({"type": "http", "method": "POST", "path": "/", "headers": [], "client": ("127.0.0.1", 9000)})


def test_arabic_bank_message_is_parsed_without_otp_content():
    parsed = parse_financial_message("SNB", "شراء عن طريق نقاط البيع بمبلغ ١٢٣٫٤٥ ر.س بطاقة مدى **7304", datetime(2026, 10, 20, 12, tzinfo=UTC))
    assert parsed is not None
    assert parsed.operation_type == "Expense"
    assert str(parsed.amount) == "123.45"
    assert parsed.currency == "SAR"
    assert parsed.card_last4 == "7304"
    assert parse_financial_message("SNB", "رمز التحقق 1234 لا تشاركه", datetime.now(UTC)) is None


def test_historical_review_excludes_notices_and_preserves_executed_movements():
    from app.core.review_owner_nonfinancial_messages import historical_exclusion_reason

    assert historical_exclusion_reason("رمز الدخول المؤقت 123456 لا تشاركه") == "authentication"
    assert historical_exclusion_reason("لم يتم تنفيذ عملية شراء بمبلغ 125 ريال") == "declined"
    assert historical_exclusion_reason("Purchase of SAR 125 was declined") == "declined"
    assert historical_exclusion_reason("Notification\nInsufficient funds\nTransaction POS Purchase\nAmount 125") == "declined"
    assert historical_exclusion_reason("تم إصدار كشف حساب البطاقة لهذا الشهر") == "informational"
    assert historical_exclusion_reason("تم خصم مبلغ 5 ريال رسوم بعد رفض عملية شراء") is None
    assert historical_exclusion_reason("Incoming transfer SAR 150. Transaction code: 123456") is None
    assert historical_exclusion_reason("تم تنفيذ أمر بيع رقم 20260122001 الكمية المنفذة 3") is None
    assert historical_exclusion_reason("شراء عبر نقاط البيع من المتجر") is None


def test_bsf_arabic_credit_card_payment_wording_is_classified():
    body = "تسديد بطاقة ائتمانية بـ 2600.00 SAR بطاقة ائتمانية 4881* رقم حساب 0202* رصيد 3039.50 في04-11-26 17:38"
    parsed = parse_financial_message("BSF", body, datetime(2026, 11, 4, 17, 38, tzinfo=UTC))
    assert parsed is not None
    assert parsed.operation_type == "Card payment"
    assert parsed.amount == Decimal("2600.00")
    assert parsed.card_last4 == "4881"


def test_credit_limit_usage_notice_is_informational_and_not_imported():
    body = "تم استخدام 90% من الحد الائتماني بطاقة: 4881*;ائتمانية رصيد: SAR 439.50 في: 26-11-04 18:38"
    assert is_informational_message(body)
    assert parse_financial_message("BSF", body, datetime(2026, 11, 4, 18, 39, tzinfo=UTC)) is None


def test_review_evidence_preserves_the_exact_phone_message_text():
    body = "حوالة صادرة داخلية بـ SAR 44 لـ*0005 سليمان سليمان 12:34 14/12/26"
    parsed = parse_financial_message("SNB-AlAhli", body, datetime(2026, 12, 14, 9, 34, tzinfo=UTC))
    assert parsed is not None
    assert parsed.description == f"SNB-AlAhli · {body}"
    assert parsed.source_text.endswith(f" | {body}")


def test_financial_otp_prompt_is_not_a_completed_operation():
    body = "Reason: Pay bill Don't share OTP Code: 4561 Amount:SAR 208.50"
    assert parse_financial_message("anb", body, datetime(2026, 12, 14, 14, tzinfo=UTC)) is None


def test_all_common_arabic_authentication_secrets_are_rejected():
    messages = (
        "رمز الدخول المؤقت 123456 لإتمام العملية بمبلغ SAR 250.00",
        "الرقم السري المؤقت 654321 لا تشاركه مع أي شخص",
        "رمز المصادقة للعملية هو 778899 والمبلغ SAR 80.00",
        "كلمة المرور لمرة واحدة 112233 لعملية الشراء",
        "الرقم السري لمره واحده لعملية الشراء عبر الإنترنت 1234 بمبلغ SAR 75.00",
        "لا تقم بمشاركة الكود 445566 وقيمة العملية 100 ريال",
    )
    for body in messages:
        assert is_sensitive_authentication_message(body)
        assert parse_financial_message("RiyadBank", body, datetime.now(UTC)) is None


def test_optional_arabic_article_and_one_time_password_wording_are_rejected():
    messages = (
        "رمز تحقق 1234 لا تشاركه مع أي شخص",
        "رمز مؤقت:0120 لـ :تحويل داخلي - التطبيق المبلغ:SAR 44.00",
        "رمز: 5252 كلمة مرور صالحة لمرة واحدة لتأكيد العملية الشرائية بمبلغ SAR 517.50",
    )
    for body in messages:
        assert is_sensitive_authentication_message(body)
        assert parse_financial_message("AlRajhiBank", body, datetime.now(UTC)) is None

    reference = "تم تحويل مبلغ 100.00 ر.س رمز العملية 20261105003252"
    assert is_sensitive_authentication_message(reference) is False


def test_sensitive_message_is_not_preserved_in_the_server_archive():
    db = make_db()
    user = User(email="otp-guard@example.com", full_name="OTP Guard", is_active=True)
    db.add(user)
    db.commit()
    pairing = create_pairing(PairingCreate(sender_allowlist=["RiyadBank"]), db, user)
    claimed = claim_pairing(PairingClaim(
        pairing_secret=pairing["pairing_secret"], device_name="Ahmed Phone",
        installation_id="installation-otp-guard", app_version="0.2.6", os_version="Android 15",
    ), request(), db)
    device = db.query(MobileDevice).filter_by(public_id=claimed["device_id"]).one()

    result = ingest_messages(MobileMessageBatch(messages=[MobileMessageInput(
        source_id="riyad-sensitive", sender="RiyadBank",
        body="الرقم السري المؤقت 654321 لعملية بمبلغ SAR 208.50",
        received_at=datetime(2026, 12, 22, 9, tzinfo=UTC),
    )]), db, device)

    assert result["accepted"] == 0
    assert result["captured"] == 0
    assert result["ignored"] == 1
    assert db.query(MobileMessage).count() == 0
    assert db.query(ImportedOperation).count() == 0


def test_purge_removes_legacy_sensitive_rows_but_keeps_transaction_references():
    db = make_db()
    user = User(email="legacy-otp@example.com", full_name="Legacy OTP", is_active=True)
    db.add(user); db.flush()
    device = MobileDevice(
        public_id="legacy-otp-device", user_id=user.id, device_name="Phone",
        installation_id="legacy-otp-install", token_hash="legacy-otp-token",
        sender_allowlist=["AlRajhiBank"], status="ACTIVE",
    )
    batch = ImportBatch(
        user_id=user.id, filename="legacy.sms.xml", file_size=100,
        file_type="application/vnd.wealthos.sms+json",
    )
    db.add_all([device, batch]); db.flush()
    otp = ImportedOperation(
        batch_id=batch.id, operation_type="Transfer", description="AlRajhiBank · رمز مؤقت:0120",
        amount=Decimal("44"), currency="SAR", transaction_date="2026-11-03T11:52:00+00:00",
        confidence=70, source_text="2026-11-03 | AlRajhiBank | BANK | رمز مؤقت:0120",
        status="PENDING",
    )
    normal = ImportedOperation(
        batch_id=batch.id, operation_type="Transfer",
        description="SNB-Capital · تم تحويل مبلغ 100 ر.س رمز العملية 20261105003252",
        amount=Decimal("100"), currency="SAR", transaction_date="2026-11-05T07:42:00+00:00",
        confidence=90, source_text="رمز العملية 20261105003252", status="PENDING",
    )
    db.add_all([otp, normal]); db.flush()
    db.add(MobileMessage(
        user_id=user.id, device_id=device.id, source_id="legacy-otp",
        content_hash="legacy-otp-hash", sender="AlRajhiBank", body="رمز مؤقت:0120",
        received_at=datetime(2026, 11, 3, 11, 52, tzinfo=UTC), imported_operation_id=otp.id,
    ))
    db.commit()

    result = purge_sensitive_authentication_messages(db=db, user=user)

    assert result["deleted_messages"] == 1
    assert result["deleted_pending_operations"] == 1
    assert db.get(ImportedOperation, otp.id) is None
    assert db.get(ImportedOperation, normal.id) is not None
    assert db.query(ImportedOperation).count() == 1


def test_phone_banking_login_number_is_filtered_without_an_otp_label():
    body = "الرجاء استخدام الرقم 1234 للدخول لخدمات الهاتف المصرفي"
    assert is_sensitive_authentication_message(body)
    assert parse_financial_message("Jazira Bank", body, datetime(2026, 6, 11, tzinfo=UTC)) is None


def test_bsf_reversed_amount_field_does_not_read_destination_account_as_amount():
    body = "حوالة واردة\nSAR 49.52مبلغ:\n0202لـ: ****\nWadaieمن:\n0018آيبان: ****"
    parsed = parse_financial_message("BSF", body, datetime(2026, 9, 6, tzinfo=UTC))
    assert parsed is not None
    assert parsed.amount == Decimal("49.52")
    assert parsed.currency == "SAR"


def test_financial_parser_is_sender_agnostic_for_approved_institutions():
    for sender in ("SNB", "Jazira", "SNB-Capital", "anb", "SAB", "BSF", "alinma", "AlRajhiBank", "EmiratesNBD"):
        parsed = parse_financial_message(
            sender,
            "Purchase amount SAR 25.00 using card 7304",
            datetime(2026, 12, 14, 14, tzinfo=UTC),
        )
        assert parsed is not None, sender
        assert parsed.operation_type == "Expense"
        assert parsed.amount == Decimal("25.00")


def test_bill_payment_prefers_its_amount_over_fees_balance_and_card_brand():
    parsed = parse_financial_message(
        "SAB",
        "سداد فاتورة SAR ۵٬۷۰۰٫۰۰ للمفوتر | رسوم USD 1.00 | بطاقة Visa Cashback | الرصيد المتاح USD 0.00",
        datetime(2026, 11, 3, tzinfo=UTC),
    )
    assert parsed is not None
    assert parsed.operation_type == "Expense"
    assert parsed.amount == Decimal("5700.00")
    assert parsed.currency == "SAR"


def test_remaining_balance_does_not_supply_a_missing_transaction_amount():
    parsed = parse_financial_message(
        "Jazira", "شراء من البطاقة | الرصيد المتاح SAR 500.00",
        datetime(2026, 11, 3, tzinfo=UTC),
    )
    assert parsed is not None
    assert parsed.amount is None


def test_alrajhi_incoming_transfer_reads_sr_amount_and_currency():
    parsed = parse_financial_message(
        "AlRajhiBank",
        "حوالة داخلية واردة بـSR 44 لـ1168 من7304;أحمد الغامدي",
        datetime(2026, 11, 3, 14, 30, tzinfo=UTC),
    )

    assert parsed is not None
    assert parsed.operation_type == "Transfer"
    assert parsed.amount == Decimal("44")
    assert parsed.currency == "SAR"
    assert _owner_aware_operation_type(parsed.operation_type, parsed.description, {"1168", "7304"}) == "Transfer"


def test_alrajhi_outgoing_transfer_prefers_transfer_amount_over_fee():
    parsed = parse_financial_message(
        "AlRajhiBank",
        "حوالة محلية صادرة بـSR 1164.42 من1168 لـ0202;Ahmed AlGhamdi رسوم:SR 0.58",
        datetime(2026, 12, 22, 10, 38, tzinfo=UTC),
    )

    assert parsed is not None
    assert parsed.operation_type == "Transfer"
    assert parsed.amount == Decimal("1164.42")
    assert parsed.currency == "SAR"


def test_transfer_classification_uses_owned_source_and_destination_accounts():
    owned = {"0202", "2305"}
    own_account = "حوالة مالية صادرة من حساب: 3774** إلى حساب: 0202** القيمة: SAR 252.13"
    third_party = "حوالة صادرة داخلية بـ SAR 44 لـ*0005 سليمان سليمان"
    unknown_destination = "Outgoing transfer amount SAR 75.00 to beneficiary Ahmed"
    own_incoming = "حوالة واردة داخلية ب 500 SAR من*2305 أحمد الغامدي"
    third_party_incoming = "حوالة واردة داخلية ب 500 SAR من*9700 عبدالله الغامدي"
    unknown_source = "Incoming transfer amount SAR 500 from Abdullah"
    named_colleague = "حوالة واردة داخلية مبلغ 500 SAR مرسل عبدالله الغامدي"
    wadaie_withdrawal = "حوالة واردة محلية ب 500 SAR من *0018 Wadaie"
    anb_third_party = "Incoming Transfer Approved To:0015 Amount:SAR 507.69 Sender:شركة مواسم الهجرة المحدودة IBAN:9700 Bank:SAUDI NATIONAL BANK"
    broker_withdrawal = "إيداع حوالة واردة (سريع) من: ALKHABEER CAPITAL CO آيبان: 0018 مبلغ: SAR 86.47"
    broker_funding = "حوالة صادرة محلية ب 500 SAR ل*0018 Wadaie"

    assert _owner_aware_operation_type("Transfer", own_account, owned) == "Transfer"
    assert _owner_aware_operation_type("Transfer", third_party, owned) == "Expense"
    assert _owner_aware_operation_type("Transfer", unknown_destination, owned) == "Transfer"
    assert _owner_aware_operation_type("Transfer", own_incoming, owned) == "Transfer"
    assert _owner_aware_operation_type("Transfer", third_party_incoming, owned) == "Income"
    assert _owner_aware_operation_type("Transfer", unknown_source, owned) == "Income"
    assert _owner_aware_operation_type("Transfer", named_colleague, owned) == "Income"
    assert _owner_aware_operation_type("Transfer", wadaie_withdrawal, owned) == "Transfer"
    assert _owner_aware_operation_type("Transfer", anb_third_party, owned) == "Income"
    assert _owner_aware_operation_type("Transfer", anb_third_party, owned | {"9700"}) == "Transfer"
    assert _owner_aware_operation_type("Transfer", broker_withdrawal, owned) == "Transfer"
    assert _owner_aware_operation_type("Transfer", broker_funding, owned) == "Transfer"
    assert _owner_aware_operation_type("Card payment", third_party, owned) == "Card payment"


def test_alrajhi_internal_outgoing_wording_to_external_account_is_expense():
    body = "حوالة داخلية صادرة بـSR 44 من1168 لـ4336;عبدالله الجهني 26/11/3 14:53"

    assert _owner_aware_operation_type("Transfer", body, {"1168", "7304", "0202"}) == "Expense"


def test_ingestion_classifies_third_party_outgoing_transfer_as_expense():
    db = make_db()
    user = User(email="owner-aware@example.com", full_name="Owner Aware", is_active=True)
    db.add(user); db.flush()
    db.add(BankAccount(
        user_id=user.id, bank_name="SNB", account_type="CURRENT",
        account_name="Current account", account_identifier="2305",
        account_identifier_normalized="2305", current_balance=Decimal("0"),
    ))
    db.commit()
    pairing = create_pairing(PairingCreate(sender_allowlist=["SNB-AlAhli"]), db, user)
    claimed = claim_pairing(PairingClaim(
        pairing_secret=pairing["pairing_secret"], device_name="Ahmed Phone",
        installation_id="installation-owner-aware", app_version="0.2.2", os_version="Android 15",
    ), request(), db)
    device = db.query(MobileDevice).filter_by(public_id=claimed["device_id"]).one()
    result = ingest_messages(MobileMessageBatch(messages=[
        MobileMessageInput(
            source_id="own-transfer", sender="SNB-AlAhli",
            body="حوالة صادرة داخلية ب 500 SAR ل*2305 أحمد",
            received_at=datetime(2026, 12, 14, 12, tzinfo=UTC),
        ),
        MobileMessageInput(
            source_id="third-party-transfer", sender="SNB-AlAhli",
            body="حوالة صادرة داخلية ب 44 SAR ل*0005 سليمان",
            received_at=datetime(2026, 12, 14, 13, tzinfo=UTC),
        ),
    ], history_sync=True), db, device)

    assert result["accepted"] == 2
    operations = db.query(ImportedOperation).order_by(ImportedOperation.transaction_date).all()
    assert [operation.operation_type for operation in operations] == ["Transfer", "Expense"]


def test_existing_pending_transfers_are_reclassified_without_touching_confirmed_rows():
    db = make_db()
    user = User(email="reclassify@example.com", full_name="Reclassify", is_active=True)
    db.add(user); db.flush()
    db.add(BankAccount(
        user_id=user.id, bank_name="SNB", account_type="CURRENT",
        account_name="Current account", account_identifier="2305",
        account_identifier_normalized="2305", current_balance=Decimal("0"),
    ))
    batch = ImportBatch(user_id=user.id, filename="mobile.sms.xml", file_size=10, file_type="application/xml")
    db.add(batch); db.flush()
    body = "حوالة صادرة داخلية ب 44 SAR ل*0005 سليمان"
    pending = ImportedOperation(
        batch_id=batch.id, operation_type="Transfer", description=f"SNB-AlAhli · {body}",
        amount=Decimal("44"), currency="SAR", transaction_date="2026-12-14T12:00:00+03:00",
        confidence=84, source_text=f"2026-12-14T12:00+03:00 | SNB-AlAhli | BANK | {body}", status="PENDING",
    )
    confirmed = ImportedOperation(
        batch_id=batch.id, operation_type="Transfer", description=f"SNB-AlAhli · {body}",
        amount=Decimal("44"), currency="SAR", transaction_date="2026-12-14T13:00:00+03:00",
        confidence=84, source_text=f"2026-12-14T13:00+03:00 | SNB-AlAhli | BANK | {body}", status="CONFIRMED",
    )
    incoming_body = "حوالة واردة داخلية ب 500 SAR من*9700 عبدالله الغامدي"
    incoming = ImportedOperation(
        batch_id=batch.id, operation_type="Transfer", description=f"SNB-AlAhli · {incoming_body}",
        amount=Decimal("500"), currency="SAR", transaction_date="2026-12-15T10:27:00+03:00",
        confidence=84, source_text=f"2026-12-15T10:27+03:00 | SNB-AlAhli | BANK | {incoming_body}", status="PENDING",
    )
    credited_body = "تم إيداع مبلغ SAR 125 في حسابك من حساب 2305"
    credited = ImportedOperation(
        batch_id=batch.id, operation_type="Income", description=f"SNB-AlAhli · {credited_body}",
        amount=Decimal("125"), currency="SAR", transaction_date="2026-12-15T11:00:00+03:00",
        confidence=84, source_text=f"2026-12-15T11:00+03:00 | SNB-AlAhli | BANK | {credited_body}", status="PENDING",
    )
    db.add_all([pending, confirmed, incoming, credited]); db.commit()

    result = reclassify_pending_outgoing_transfers(db=db, user=user, since=date(2026, 11, 1))

    assert result["reclassified"] == 3
    assert db.get(ImportedOperation, pending.id).operation_type == "Expense"
    assert db.get(ImportedOperation, incoming.id).operation_type == "Income"
    assert db.get(ImportedOperation, credited.id).operation_type == "Transfer"
    assert db.get(ImportedOperation, confirmed.id).operation_type == "Transfer"


def test_reclassification_accepts_historical_day_first_dates():
    db = make_db()
    user = User(email="day-first@example.com", full_name="Day First", is_active=True)
    db.add(user); db.flush()
    batch = ImportBatch(user_id=user.id, filename="historical.sms.xml", file_size=10, file_type="application/xml")
    db.add(batch); db.flush()
    body = "Incoming Transfer Approved To:0015 Amount:SAR 507.69 Sender:شركة مواسم الهجرة المحدودة IBAN:9700 Bank:SAUDI NATIONAL BANK"
    operation = ImportedOperation(
        batch_id=batch.id, operation_type="Transfer", description=f"anb · {body}",
        amount=Decimal("507.69"), currency="SAR", transaction_date="14/12/2026 12:10",
        confidence=84, source_text=f"14/12/2026 12:10 | anb | BANK | {body}", status="PENDING",
    )
    db.add(operation); db.commit()

    result = reclassify_pending_outgoing_transfers(db=db, user=user, since=date(2026, 11, 1))

    assert result["reclassified"] == 1
    assert db.get(ImportedOperation, operation.id).operation_type == "Income"


def test_reclassification_prefers_durable_description_over_legacy_envelope():
    db = make_db()
    user = User(email="legacy-envelope@example.com", full_name="Legacy Envelope", is_active=True)
    db.add(user); db.flush()
    batch = ImportBatch(user_id=user.id, filename="legacy.sms.xml", file_size=10, file_type="application/xml")
    db.add(batch); db.flush()
    body = "Incoming Transfer Approved To:0015 Amount:SAR 507.69 Sender:شركة مواسم الهجرة المحدودة IBAN:9700 Bank:SAUDI NATIONAL BANK"
    operation = ImportedOperation(
        batch_id=batch.id, operation_type="Transfer", description=f"anb · {body}",
        amount=Decimal("507.69"), currency="SAR", transaction_date="14/12/2026 12:10",
        confidence=84, source_text="legacy | connector | envelope | metadata-without-the-message", status="PENDING",
    )
    db.add(operation); db.commit()

    result = reclassify_pending_outgoing_transfers(db=db, user=user, since=date(2026, 11, 1))

    assert result["reclassified"] == 1
    assert db.get(ImportedOperation, operation.id).operation_type == "Income"


def test_reclassification_accepts_two_digit_historical_year():
    db = make_db()
    user = User(email="short-year@example.com", full_name="Short Year", is_active=True)
    db.add(user); db.flush()
    batch = ImportBatch(user_id=user.id, filename="short-year.sms.xml", file_size=10, file_type="application/xml")
    db.add(batch); db.flush()
    body = "Incoming Transfer Approved To:0015 Amount:SAR 507.69 Sender:شركة مواسم الهجرة المحدودة IBAN:9700 Bank:SAUDI NATIONAL BANK"
    operation = ImportedOperation(
        batch_id=batch.id, operation_type="Transfer", description=f"anb · {body}",
        amount=Decimal("507.69"), currency="SAR", transaction_date="14-12-26 12:10",
        confidence=84, source_text=body, status="PENDING",
    )
    db.add(operation); db.commit()

    result = reclassify_pending_outgoing_transfers(db=db, user=user, since=date(2026, 11, 1))

    assert result["reclassified"] == 1
    assert db.get(ImportedOperation, operation.id).operation_type == "Income"


def test_counterparty_name_does_not_override_source_account_ownership():
    body = "Incoming Transfer Approved To:0015 Amount:SAR 507.69 Sender:شركة مواسم الهجرة المحدودة"

    assert _owner_aware_operation_type("Transfer", body, {"9700"}) == "Income"
    assert _owner_aware_operation_type("Transfer", f"{body} IBAN:9700", {"9700"}) == "Transfer"


def test_all_incoming_funds_formats_use_source_account_ownership():
    owned = {"2305", "6042"}
    cases = (
        ("Income", "تم إيداع مبلغ SAR 500 في حسابك من حساب 2305", "Transfer"),
        ("Income", "تم إيداع مبلغ SAR 500 في حسابك من حساب 9700", "Income"),
        ("Income", "تم تحويل مبلغ 500 SAR إلى حسابك من الحساب المنتهي بـ 6042", "Transfer"),
        ("Income", "Your account has been credited Amount: SAR 500 from account 2305", "Transfer"),
        ("Income", "Funds received Amount: SAR 500 from account 9700", "Income"),
        ("Transfer", "حوالة واردة بمبلغ 500 SAR من 2305", "Transfer"),
        ("Transfer", "حوالة واردة بمبلغ 500 SAR من 9700", "Income"),
        # Unknown bank wording still follows the source account, not keywords.
        ("Income", "تمت إضافة 500 ريال بنجاح — المصدر حساب 2305", "Transfer"),
        ("Income", "Balance increased SAR 500 from account 9700", "Income"),
    )
    for operation_type, body, expected in cases:
        assert _owner_aware_operation_type(operation_type, body, owned) == expected


def test_reclassification_does_not_skip_unknown_legacy_date_envelope():
    db = make_db()
    user = User(email="unknown-date@example.com", full_name="Unknown Date", is_active=True)
    db.add(user); db.flush()
    batch = ImportBatch(user_id=user.id, filename="unknown-date.sms.xml", file_size=10, file_type="application/xml")
    db.add(batch); db.flush()
    body = "Incoming Transfer Approved To:0015 Amount:SAR 507.69 Sender:شركة مواسم الهجرة المحدودة IBAN:9700 Bank:SAUDI NATIONAL BANK"
    operation = ImportedOperation(
        batch_id=batch.id, operation_type="Transfer", description=f"anb · {body}",
        amount=Decimal("507.69"), currency="SAR", transaction_date="legacy-date-envelope",
        confidence=84, source_text=body, status="PENDING",
    )
    db.add(operation); db.commit()

    result = reclassify_pending_outgoing_transfers(db=db, user=user, since=date(2026, 11, 1))

    assert result["reclassified"] == 1
    assert db.get(ImportedOperation, operation.id).operation_type == "Income"


def test_bsf_purchase_prefers_transaction_amount_over_fee_and_available_balance():
    first = parse_financial_message(
        "BSF",
        "شراء: SAR 65.00 برسوم العملية 0.00 من بطاقة ائتمانية 4881 والرصيد المتوفر SAR 1631.53",
        datetime(2026, 12, 13, 21, 11, tzinfo=UTC),
    )
    second = parse_financial_message(
        "BSF",
        "شراء\u200f بقيمة: SAR\u200e 208.50 برسوم 0.00 باستخدام بطاقة ائتمانية 4881 والمبلغ الإجمالي المستحق SAR\u061c 10776.97",
        datetime(2026, 12, 13, 22, 26, tzinfo=UTC),
    )
    assert first is not None and first.amount == Decimal("65.00")
    assert second is not None and second.amount == Decimal("208.50")


def test_bsf_purchase_with_channel_phrase_uses_first_transaction_currency_amount():
    internet = parse_financial_message(
        "BSF",
        "شراء إنترنت بـ SAR 208.50 رسوم العملية:0.00 من Glwrz بطاقة ائتمانية 4881* من خلال Apple Pay المبلغ الإجمالي المستحق SAR 10776.97 الرصيد المتوفر: SAR 1423.03",
        datetime(2026, 12, 13, 22, 26, tzinfo=UTC),
    )
    point_of_sale = parse_financial_message(
        "BSF",
        "شراء عبر نقاط البيع بـ SAR 65.00 رسوم العملية:0.00 من Centrepoint Dana Mall بطاقة ائتمانية 4881* من خلال Mada Pay المبلغ الإجمالي المستحق SAR 10568.47 الرصيد المتوفر: SAR 1631.53",
        datetime(2026, 12, 13, 21, 11, tzinfo=UTC),
    )
    assert internet is not None and internet.amount == Decimal("208.50")
    assert point_of_sale is not None and point_of_sale.amount == Decimal("65.00")


def test_snb_pos_purchase_accepts_amount_before_currency_and_ignores_remaining_balance():
    parsed = parse_financial_message(
        "SNB-AlAhli",
        "شراء-POS\nبـ21.00 SAR\nمن AWOAD ALH\nإئتمانية **1170 (Mada Pay)\nفي 15/12/26 14:35\nالصرف المتبقي 840.32 SAR",
        datetime(2026, 12, 15, 14, 35, tzinfo=UTC),
    )
    assert parsed is not None
    assert parsed.operation_type == "Expense"
    assert parsed.amount == Decimal("21.00")
    assert parsed.currency == "SAR"


def test_amount_repair_falls_back_to_visible_sms_description():
    description = (
        "SNB-AlAhli · شراء-POS\nبـ21.00 SAR\nمن AWOAD ALH\nإئتمانية **1170 "
        "(Mada Pay)\nفي 15/12/26 14:35\nالصرف المتبقي 840.32 SAR"
    )

    assert amount_from_evidence("legacy malformed evidence", description) == Decimal("21.00")


def test_incomplete_import_is_repaired_without_mobile_message_link():
    db = make_db()
    user = User(email="repair@example.com", full_name="Repair Test", is_active=True)
    db.add(user); db.flush()
    batch = ImportBatch(
        user_id=user.id, filename="wealthos-connect-reparse.sms.xml",
        file_size=100, file_type="application/vnd.wealthos.sms+json",
    )
    db.add(batch); db.flush()
    body = "تمت عملية شراء بقيمة SAR 208.50 برسوم 0.00 والرصيد المتوفر SAR 14230.03"
    operation = ImportedOperation(
        batch_id=batch.id, operation_type="Expense", description=f"BSF · {body}",
        amount=None, currency="SAR", transaction_date="2026-12-13T22:26:00+03:00",
        confidence=71, source_text=f"2026-12-13T22:26+03:00 | BSF | BANK | {body}",
        status="PENDING",
    )
    db.add(operation); db.commit()

    result = refresh_incomplete_mobile_operations(db=db, user=user, since=date(2026, 11, 1))

    assert result["checked"] == 1
    assert result["refreshed"] == 1
    assert result["remaining"] == 0
    assert result["refreshed_ids"] == [operation.id]
    assert db.get(ImportedOperation, operation.id).amount == Decimal("208.50")


def test_pairing_and_ingestion_create_one_review_operation_and_dedupe():
    db = make_db()
    user = User(email="mobile@example.com", full_name="Mobile Test", is_active=True)
    db.add(user)
    db.commit()
    pairing = create_pairing(PairingCreate(sender_allowlist=[]), db, user)
    claimed = claim_pairing(PairingClaim(
        pairing_secret=pairing["pairing_secret"],
        device_name="Ahmed Phone",
        installation_id="installation-123",
        app_version="0.1.0",
        os_version="Android 16",
    ), request(), db)
    device = db.query(MobileDevice).filter_by(public_id=claimed["device_id"]).one()
    message = MobileMessageInput(
        source_id="sms-42",
        sender="SNB",
        body="Purchase amount SAR 48.75 using card **7304",
        received_at=datetime(2026, 10, 20, 12, tzinfo=UTC),
    )
    first = ingest_messages(MobileMessageBatch(messages=[message], history_sync=True), db, device)
    second = ingest_messages(MobileMessageBatch(messages=[message], history_sync=True), db, device)
    assert first["accepted"] == 1
    assert first["review_required"] is True
    assert second["accepted"] == 0
    assert second["duplicates"] == 1
    assert first["submitted"] == first["accounted"] == 1
    assert first["complete"] is True
    assert db.query(MobileMessage).count() == 1
    operation = db.query(ImportedOperation).one()
    assert operation.status == "PENDING"
    assert operation.amount == 48.75
    assert operation.card_last4 == "7304"


def test_history_batch_accounts_for_overlapping_messages_without_rolling_back_unique_rows():
    db = make_db()
    user = User(email="history-overlap@example.com", full_name="History Overlap", is_active=True)
    db.add(user)
    db.commit()
    pairing = create_pairing(PairingCreate(sender_allowlist=["SNB"]), db, user)
    claimed = claim_pairing(PairingClaim(
        pairing_secret=pairing["pairing_secret"], device_name="Ahmed Phone",
        installation_id="installation-history-overlap", app_version="0.3.0", os_version="Android 15",
    ), request(), db)
    device = db.query(MobileDevice).filter_by(public_id=claimed["device_id"]).one()
    purchase = MobileMessageInput(
        source_id="history-snb-80", sender="SNB-AlAhli",
        body="شراء-POS بـ SAR 80.00 من Raghad Lu إئتمانية **1170 (Mada Pay) في 03/11/26 21:28 الصرف المتبقي SAR 363.47",
        received_at=datetime(2026, 11, 3, 18, 28, tzinfo=UTC),
    )

    result = ingest_messages(MobileMessageBatch(messages=[purchase, purchase], history_sync=True), db, device)

    assert result["submitted"] == result["accounted"] == 2
    assert result["complete"] is True
    assert result["accepted"] == 1
    assert result["duplicates"] == 1
    assert db.query(MobileMessage).count() == 1
    assert db.query(ImportedOperation).count() == 1


def test_built_in_abyan_trade_sender_is_accepted_for_existing_device_allowlist():
    db = make_db()
    user = User(email="abyan@example.com", full_name="Abyan Test", is_active=True)
    db.add(user)
    db.commit()
    pairing = create_pairing(PairingCreate(sender_allowlist=["SNB"]), db, user)
    claimed = claim_pairing(PairingClaim(
        pairing_secret=pairing["pairing_secret"],
        device_name="Ahmed Phone",
        installation_id="installation-abyan",
        app_version="0.2.2",
        os_version="Android 15",
    ), request(), db)
    device = db.query(MobileDevice).filter_by(public_id=claimed["device_id"]).one()
    result = ingest_messages(MobileMessageBatch(messages=[MobileMessageInput(
        source_id="abyan-trade-1",
        sender="Abyan Trade",
        body="تم تنفيذ شراء سهم بمبلغ 25.00 SAR",
        received_at=datetime(2026, 11, 18, 20, tzinfo=UTC),
    )]), db, device)
    assert result["accepted"] == 1
    operation = db.query(ImportedOperation).one()
    assert operation.operation_type == "Trade"
    assert operation.amount == 25


def test_private_investment_senders_are_kept_for_existing_device_allowlist():
    device = MobileDevice(sender_allowlist=["SNB"])
    senders = set(_effective_sender_allowlist(device))
    assert {"Abyan Trade", "ABYAN", "AfaqCapital", "Alkhabeer"} <= senders
    assert {"SNB-Capital", "alinmaCPTL", "ALRajhiCPTL"} <= senders


def test_afaq_cash_distribution_is_imported_but_marketing_is_not():
    received_at = datetime(2026, 11, 30, 12, 5, tzinfo=UTC)
    distribution = parse_financial_message(
        "AfaqCapital",
        (
            "النوع: توزيعات نقدية من: صندوق مدفوع للتمويل الغير مباشر "
            "الى: 965799870988820 المبلغ: 44.95 ر.س في: 2026-11-30 15:00:12"
        ),
        received_at,
    )

    assert distribution is not None
    assert distribution.operation_type == "Income"
    assert distribution.amount == Decimal("44.95")
    assert distribution.currency == "SAR"
    assert distribution.description.startswith("AfaqCapital · النوع: توزيعات نقدية")

    marketing = parse_financial_message(
        "AfaqCapital",
        "صندوق آفاق للتوزيعات متاح للاشتراك. اطّلع على التفاصيل عبر التطبيق.",
        received_at,
    )
    assert marketing is None


def test_abyan_managed_portfolio_confirmation_is_an_investment_transfer():
    parsed = parse_financial_message(
        "ABYAN",
        (
            "The amount of 250.00 SAR has been successfully invested in the "
            "Family portfolio wallet! You can view your wallet via the app"
        ),
        datetime(2026, 11, 1, 8, 21, tzinfo=UTC),
    )

    assert parsed is not None
    assert parsed.operation_type == "Transfer"
    assert parsed.amount == Decimal("250.00")
    assert parsed.currency == "SAR"


def test_abyan_managed_portfolio_profit_allocation_is_income():
    parsed = parse_financial_message(
        "ABYAN",
        (
            "Profit distributions of 6.07 SAR from the Family portfolio "
            "portfolio for 11/2026 have been allocated. You can view the "
            "details in the app under monthly distributions"
        ),
        datetime(2026, 11, 29, 10, 29, tzinfo=UTC),
    )

    assert parsed is not None
    assert parsed.operation_type == "Income"
    assert parsed.amount == Decimal("6.07")
    assert parsed.currency == "SAR"


def test_ejar_rent_receipt_is_income_but_contract_notice_is_not():
    received_at = datetime(2026, 10, 23, 10, 54, tzinfo=UTC)
    receipt = parse_financial_message(
        "EJAR",
        (
            "مرحبا أحمد: نفيدك بسداد المستأجر زياد آياد عبدالمعين حسوبه "
            "مبلغ بقيمة 17,000.00 ريال للعقد رقم 10207353367 وجاري تحويله "
            "إلى حسابك البنكي المرتبط بالعقد والمنتهي بـ 7001 خلال 5 أيام عمل."
        ),
        received_at,
    )

    assert receipt is not None
    assert receipt.operation_type == "Income"
    assert receipt.amount == Decimal("17000.00")
    assert receipt.currency == "SAR"
    assert receipt.description.startswith("EJAR · مرحبا أحمد")
    assert "| RENTAL_PLATFORM |" in receipt.source_text

    contract_notice = parse_financial_message(
        "EJAR",
        (
            "عزيزنا أحمد نفيدك بتوثيق العقد رقم #10607508082 بنجاح، "
            "وسيكون العقد نشطًا بتاريخ 2027-01-01."
        ),
        received_at,
    )
    assert contract_notice is None


def test_list_devices_serializes_mobile_connection_without_ingestion_state():
    db = make_db()
    user = User(email="devices@example.com", full_name="Devices Test", is_active=True)
    db.add(user)
    db.flush()
    device = MobileDevice(
        public_id="device-list", user_id=user.id, device_name="Ahmed Phone",
        installation_id="devices-install", token_hash="devices-token",
        sender_allowlist=["SNB"], status="ACTIVE",
    )
    db.add(device)
    db.commit()

    result = list_devices(db=db, user=user)

    assert len(result) == 1
    assert result[0]["public_id"] == "device-list"
    assert result[0]["device_name"] == "Ahmed Phone"
    assert result[0]["sender_allowlist"] == ["SNB"]


def test_trusted_unparsed_message_is_preserved_for_future_reconciliation():
    db = make_db()
    user = User(email="audit@example.com", full_name="Audit Test", is_active=True)
    db.add(user); db.flush()
    device = MobileDevice(
        public_id="device-audit", user_id=user.id, device_name="Phone",
        installation_id="audit-install", token_hash="audit-token",
        sender_allowlist=["Abyan Trade"], status="ACTIVE",
    )
    db.add(device); db.commit()
    result = ingest_messages(MobileMessageBatch(messages=[MobileMessageInput(
        source_id="unparsed-1", sender="Abyan Trade",
        body="تم إتمام الإجراء بنجاح المرجع 12345",
        received_at=datetime(2026, 12, 1, 12, tzinfo=UTC),
    )]), db, device)
    assert result["accepted"] == 0
    assert result["captured"] == 1
    assert result["unparsed"] == 1
    assert db.query(MobileMessage).one().imported_operation_id is None


def test_trade_parser_adds_review_metadata_for_buy_and_sell():
    bought = parse_financial_message(
        "Abyan Trade", "Executed buy 10 shares GPIQ price 49.25 USD",
        datetime(2026, 10, 20, 12, tzinfo=UTC),
    )
    sold = parse_financial_message(
        "Abyan Trade", "تم تنفيذ بيع 5 أسهم IYRI بسعر 48.50 USD",
        datetime(2026, 11, 20, 12, tzinfo=UTC),
    )
    assert bought is not None and "side=BUY" in bought.description and "quantity=10" in bought.description
    assert sold is not None and "side=SELL" in sold.description and "quantity=5" in sold.description


def test_snb_capital_arabic_sale_is_kept_as_a_trade():
    sold = parse_financial_message(
        "SNB-Capital",
        "تم تنفيذ أمر بيع رقم 012611110001106 للرمز 4347 - الشركة بنيان ريت "
        "(بتاريخ 2026-11-11 10:10:00، الكمية المنفذة 12، سعر التنفيذ 8.510000 ريال) "
        "المحفظة 01124848145 العمولة: 0.17 ريال. ضريبة القيمة المضافة 0.02 ريال، "
        "المبلغ المنفذ: 101.93 ريال.",
        datetime(2026, 11, 11, 7, 10, tzinfo=UTC),
    )

    assert sold is not None
    assert sold.operation_type == "Trade"
    assert sold.amount == Decimal("101.93")
    assert sold.currency == "SAR"


def test_snb_capital_only_keeps_the_cumulative_final_notice_actionable():
    from types import SimpleNamespace
    from app.document_imports.snb_capital_orders import reconcile_snb_capital_orders, source_execution

    template = (
        "\u062a\u0645 \u062a\u0646\u0641\u064a\u0630 \u0623\u0645\u0631 \u0628\u064a\u0639 \u0631\u0642\u0645 012611110001106. {partial} "
        "\u0644\u0644\u0631\u0645\u06324347 \u0627\u0644\u0643\u0645\u064a\u0629 \u0627\u0644\u0645\u0646\u0641\u0630\u0629 {quantity} \u0633\u0639\u0631\u0627\u0644\u062a\u0646\u0641\u064a\u0630 8.51 "
        "\u0627\u0644\u0645\u062d\u0641\u0638\u0629 01124848145 \u0627\u0644\u0639\u0645\u0648\u0644\u0629: 0.17 \u0636\u0631\u064a\u0628\u0629 \u0627\u0644\u0642\u064a\u0645\u0629 \u0627\u0644\u0645\u0636\u0627\u0641\u0629 0.02"
    )
    rows = [
        SimpleNamespace(id=i, batch_id=i, status="PENDING", manual_operation_type=None, source_text=None,
                        description="SNB-Capital \u00b7" + " " + template.format(quantity=quantity, partial=partial))
        for i, quantity, partial in [(1, 3, "\u062a\u0646\u0641\u064a\u0630 \u062c\u0632\u0626\u064a"), (2, 12, ""), (3, 12, "")]
    ]
    fill = source_execution(rows[0])
    assert fill.partial and fill.symbol == "4347"
    assert fill.commission == Decimal("0.17") and fill.vat == Decimal("0.02")
    keys = {fill.key}
    reconcile_snb_capital_orders(rows[:1], keys)
    assert rows[0].status == "AWAITING_FINAL"
    reconcile_snb_capital_orders(reversed(rows), keys)
    assert [row.status for row in rows] == ["DUPLICATE", "PENDING", "DUPLICATE"]


def test_capital_draft_review_is_scoped_to_the_verified_owner_and_preserves_posted_entries():
    from app.accounting.models import JournalEntry
    from app.core.models.entity import Entity
    from app.core.review_owner_capital_drafts import review_owner_capital_drafts
    from app.investing.models.broker import Broker
    from app.investing.models.portfolio import Portfolio

    with make_db() as db:
        db.add_all([
            User(id=1, email="owner@example.com", full_name="Owner"),
            User(id=2, email="tester@example.com", full_name="Tester"),
            BankAccount(id=2, user_id=1, bank_name="SNB", account_name="Payroll",
                        account_identifier="7304", account_type="Checking"),
            Entity(id=1, user_id=1, code="OWNER", name="Owner", entity_type="PERSON", base_currency_id=1),
            Broker(id=1, user_id=1, code="SNBC", name="AlAhli Tadawul"),
            Portfolio(id=10, code="PERSONAL", name="Saudi Stocks", entity_id=1, broker_id=1,
                      portfolio_number="8145", base_currency_id=1, objective_id=1, strategy_id=1),
            ImportBatch(id=1, user_id=1, filename="owner.sms", file_size=1),
            ImportBatch(id=2, user_id=2, filename="tester.sms", file_size=1),
            JournalEntry(id=11, user_id=1, description="Previously posted", related_reference="trade:9"),
        ])
        db.flush()
        def draft(row_id, batch, order, partial=False, posted=False):
            body = (f"تم تنفيذ أمر بيع رقم {order}. "
                    f"{'تنفيذ جزئي' if partial else ''} للرمز4347 الكمية المنفذة {3 if partial else 12} "
                    "سعرالتنفيذ 8.51 المحفظة 01124848145 العمولة: 0.17 ضريبة القيمة المضافة 0.02")
            return ImportedOperation(
                id=row_id, batch_id=batch, description=f"SNB-Capital · {body}", source_text="",
                operation_type="Trade", status="CONFIRMED" if posted else "PENDING",
                posting_reference="trade:9" if posted else None, confidence=96,
            )

        db.add_all([
            draft(1, 1, "012611110001106", partial=True),
            draft(2, 1, "012611110001106", posted=True),
            draft(3, 2, "012611110001106", partial=True),
            draft(4, 1, "012611110001107", partial=True),
            draft(5, 1, "012611110001108"),
        ])
        db.commit()
        result = review_owner_capital_drafts(db)
        assert result["duplicates_archived"] == 1
        assert result["finals_pending"] == 1 and result["awaiting_final"] == [4]
        assert [db.get(ImportedOperation, i).status for i in range(1, 6)] == [
            "DUPLICATE", "CONFIRMED", "PENDING", "AWAITING_FINAL", "PENDING",
        ]
        assert review_owner_capital_drafts(db)["duplicates_archived"] == 0
        entry = db.query(JournalEntry).one()
        assert (entry.id, entry.description, entry.related_reference) == (11, "Previously posted", "trade:9")


def test_abyan_occ_call_sale_uses_the_one_hundred_share_contract_multiplier():
    sold = parse_financial_message(
        "Abyan Trade",
        "Your sell order for ZETA261106C00032500 is now 'Filled' at a price of 0.4000 USD with quantity 1.",
        datetime(2026, 11, 2, 17, 50, tzinfo=UTC),
    )

    assert sold is not None
    assert sold.amount == Decimal("40.0000")
    assert "instrument=OPTION" in sold.description
    assert "option_type=CALL" in sold.description
    assert "contract_size=100" in sold.description
    assert "strategy=COVERED_CALL" in sold.description


def test_bank_and_capital_sender_identities_never_merge():
    assert canonical_sender("SNB") == "SNB"
    assert canonical_sender("SNB-AlAhli") == "SNB"
    assert canonical_sender("SNB Capital") == "SNB Capital"
    assert canonical_sender("SNB-Capital") == "SNB Capital"
    assert sender_category("SNB") == "BANK"
    assert sender_category("SNBCapital") == "BROKER"
    assert sender_is_allowed("SNB-AlAhli", {"SNB"}) is True
    assert sender_is_allowed("SNB Capital", {"SNB"}) is False
    assert sender_is_allowed("SNB-Capital", {"SNB Capital"}) is True

    bank_message = parse_financial_message(
        "SNB-AlAhli", "Purchase amount SAR 10.00 using card **7304",
        datetime(2026, 12, 14, 12, tzinfo=UTC),
    )
    broker_message = parse_financial_message(
        "SNB-Capital", "Purchase amount SAR 10.00",
        datetime(2026, 12, 14, 12, tzinfo=UTC),
    )
    assert bank_message is not None and bank_message.description.startswith("SNB-AlAhli ·")
    assert broker_message is not None and broker_message.description.startswith("SNB-Capital ·")
    assert "| BANK |" in bank_message.source_text
    assert "| BROKER |" in broker_message.source_text


def test_other_bank_and_broker_aliases_remain_separate():
    assert canonical_sender("alinma") == "Alinma Bank"
    assert canonical_sender("alinmaCPTL") == "Alinma Capital"
    assert canonical_sender("AlRajhiBank") == "Al Rajhi Bank"
    assert canonical_sender("ALRajhiCPTL") == "Al Rajhi Capital"


def test_additional_bank_sender_aliases_are_recognized():
    assert canonical_sender("Jazira Bank") == "Bank AlJazira"
    assert canonical_sender("BankAlbilad") == "Bank Albilad"
    assert canonical_sender("RiyadBank") == "Riyad Bank"
    assert canonical_sender("STCBank") == "STC Bank"
    assert canonical_sender("VisionBank") == "Vision Bank"
    assert sender_is_allowed("Bank AlJazira", {"Jazira Bank"}) is True
    assert sender_is_allowed("STCBank", {"STC Bank"}) is True


def test_reparse_restores_only_november_messages_in_phone_timeline_order():
    db = make_db()
    user = User(email="reparse@example.com", full_name="Reparse Test", is_active=True)
    db.add(user); db.flush()
    device = MobileDevice(
        public_id="device-reparse", user_id=user.id, device_name="Phone",
        installation_id="reparse-install", token_hash="reparse-token",
        sender_allowlist=["SNB"], status="ACTIVE",
    )
    db.add(device); db.flush()
    messages = [
        ("nov-02", datetime(2026, 11, 2, 12, tzinfo=UTC), "Purchase amount SAR 20.00 using card **7304"),
        ("oct-31", datetime(2026, 10, 31, 12, tzinfo=UTC), "Purchase amount SAR 10.00 using card **7304"),
        ("nov-01", datetime(2026, 11, 1, 12, tzinfo=UTC), "Purchase amount SAR 15.00 using card **7304"),
    ]
    for source_id, received_at, body in messages:
        db.add(MobileMessage(
            user_id=user.id, device_id=device.id, source_id=source_id,
            content_hash=f"hash-{source_id}", sender="SNB", body=body,
            received_at=received_at, imported_operation_id=None,
        ))
    db.commit()

    result = reparse_unlinked_mobile_messages(
        db=db, user=user, since=date(2026, 11, 1), until=date(2026, 11, 30),
    )

    assert result["reparsed"] == 2
    restored = db.query(MobileMessage).filter(MobileMessage.imported_operation_id.is_not(None)).order_by(MobileMessage.received_at).all()
    assert [item.source_id for item in restored] == ["nov-01", "nov-02"]
    assert db.query(MobileMessage).filter_by(source_id="oct-31").one().imported_operation_id is None
