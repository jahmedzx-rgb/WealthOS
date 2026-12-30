import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation

from app.mobile_bridge.senders import sender_category, sender_group


ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫٬", "01234567890123456789.,")
OTP_PATTERN = re.compile(
    r"(?:"
    r"\botp\b|"
    r"one[\s-]*time\s+(?:password|passcode|code)|"
    r"(?:verification|authentication|authorization|security|secure|access|login|sign[\s-]*in)\s+(?:code|password|passcode)|"
    r"(?:code|password|passcode)\s*(?:is|:|：)\s*\d{4,10}|"
    r"(?:do\s*not|don['’]?t|never)\s+share.{0,45}(?:otp|code|password|passcode)|"
    r"رمز(?:ك)?\s*(?:ال)?(?:تحقق|تأكيد|تفعيل|تنشيط|دخول|أمان|امان|مصادقة|توثيق|مرور|سري|مؤقت)|"
    r"(?:رمز|كود)\s*[:：]?\s*\d{4,10}.{0,45}(?:كلمة\s+(?:ال)?مرور|لمر[ةه]\s+واحد[ةه]|مؤقت)|"
    r"(?:الرمز|الكود)\s*(?:السري|المؤقت|الخاص\s+بك|للدخول|للتحقق|للتأكيد|لإتمام|لاتمام)|"
    r"(?:كلمة|رقم)\s*(?:(?:ال)?مرور|السر|السري).{0,30}(?:المؤقت(?:ة)?|لمر[ةه]\s+واحد[ةه])|"
    r"(?:لا\s*تقم\s*بمشاركة|لا\s*(?:تشارك|تفصح|تعطي|ترسل)|عدم\s*مشاركة).{0,50}(?:رمز|كود|كلمة\s+المرور|الرقم\s+السري)|"
    r"(?:رمز|كود)\s*(?:الأمان|الامان|المصادقة|التوثيق)|"
    r"(?:استخدام|استخدم)\s+الرقم\s*[:：]?\s*\d{4,10}\s+(?:للدخول|لتسجيل\s+الدخول)"
    r")",
    re.I,
)
FINANCIAL_PATTERN = re.compile(r"transaction|purchase|payment|card|credit|debit|transfer|deposit|withdraw|balance|amount|sar|usd|distribution|profit|عملية|شراء|بيع|دفع|سداد|بطاقة|ائتمان|مدى|حوالة|تحويل|إيداع|ايداع|سحب|رصيد|مبلغ|خصم|مشتريات|رسوم|عمولة|راتب|توزيع|استلام", re.I)
INFORMATIONAL_PATTERN = re.compile(
    r"(?:تم\s+استخدام|استخدامك?|استهلاك).{0,35}(?:%|بالمئة|بالمائة).{0,45}(?:الحد\s+الائتماني|حد\s+البطاقة)|"
    r"(?:you(?:'ve| have)?\s+used|usage).{0,35}(?:%|percent).{0,45}(?:credit\s+limit|card\s+limit)|"
    r"^\s*(?:(?:إ?شعار|اشعار)\s*[:：]\s*)?(?:رصيد\s+غير\s+كاف|insufficient\s+(?:funds|balance))",
    re.I,
)
AMOUNT_PATTERN = re.compile(r"(?:amount|المبلغ|مبلغ(?:\s+ب(?:قيمة|مبلغ))?|بمبلغ|قيمة)\s*(?:(?:is|of)\s*)?(?::\s*)?(?:(?:SAR|SR(?![A-Za-z])|ر\.?س|ريال|USD|\$|⃁)\s*)?([-+]?\s*\d[\d,]*(?:\.\d{1,2})?)", re.I)
CURRENCY_AMOUNT_PATTERN = re.compile(r"(?:SAR|SR(?![A-Za-z])|ر\.?س|ريال|USD|\$|⃁)\s*([-+]?\s*\d[\d,]*(?:\.\d{1,2})?)|([-+]?\s*\d[\d,]*(?:\.\d{1,2})?)\s*(?:SAR|SR(?![A-Za-z])|ر\.?س|ريال|USD|\$|⃁)", re.I)
REVERSED_AMOUNT_FIELD_PATTERN = re.compile(
    r"^[ \t]*(?:SAR|SR(?![A-Za-z])|ر\.?س|ريال|USD|\$|⃁)[ \t]*"
    r"([-+]?[ \t]*\d[\d,]*(?:\.\d{1,2})?)[ \t]*(?:المبلغ|مبلغ|القيمة)[ \t]*[:：][ \t]*$",
    re.I | re.M,
)
BALANCE_FIELD_PATTERN = re.compile(
    r"\b(?:available\s+balance|remaining\s+(?:balance|limit)|balance\s*[:：])|"
    r"(?:الرصيد\s+(?:المتاح|المتوفر|المتبقي)|الصرف\s+المتبقي)",
    re.I,
)
PAYMENT_AMOUNT_PATTERN = re.compile(
    r"(?:سداد\s+فاتورة|تسديد\s+فاتورة|\b(?:SADAD|bill)\s+payment\b)\s*[:：]?\s*"
    r"(?:" + CURRENCY_AMOUNT_PATTERN.pattern + r")",
    re.I,
)
BROKER_EXECUTED_AMOUNT_PATTERN = re.compile(
    r"(?:صافي\s+)?المبلغ\s+المنفذ\s*[:：]?\s*"
    r"([-+]?\s*\d[\d,]*(?:\.\d{1,2})?)\s*(?:ر\.?س|ريال|SAR)",
    re.I,
)
TRANSFER_CURRENCY_AMOUNT_PATTERN = re.compile(
    r"(?:transfer|حوالة|تحويل).{0,80}?"
    r"(?:SAR|SR(?![A-Za-z])|ر\.?س|ريال|USD|\$|⃁)\s*"
    r"([-+]?\s*\d[\d,]*(?:\.\d{1,2})?)",
    re.I,
)
TRANSACTION_CURRENCY_AMOUNT_PATTERN = re.compile(
    r"(?:purchase|payment|withdrawal|withdraw|شراء|مشتريات|سحب)"
    # Android notifications often put the verb and amount on separate lines.
    r"[^\d]{0,80}?"
    r"(?:SAR|SR(?![A-Za-z])|ر\.?س|USD|\$|⃁)\s*"
    r"([-+]?\s*\d[\d,]*(?:\.\d{1,2})?)",
    re.I,
)
TRANSACTION_AMOUNT_CURRENCY_PATTERN = re.compile(
    r"(?:purchase|payment|withdrawal|withdraw|شراء|مشتريات|سحب)"
    r"[^\d]{0,80}?"
    r"([-+]?\s*\d[\d,]*(?:\.\d{1,2})?)\s*"
    r"(?:SAR|SR(?![A-Za-z])|ر\.?س|USD|\$|⃁)",
    re.I,
)
TRANSACTION_AMOUNT_PATTERN = re.compile(
    r"(?:purchase|payment|withdrawal|withdraw|شراء|مشتريات|سحب)"
    r"\s*(?:ب(?:مبلغ|قيمة)\s*)?"
    r"(?:[:：\-–—]\s*)?"
    r"(?:(?:SAR|SR(?![A-Za-z])|ر\.?س|USD|\$|⃁)\s*)?"
    r"([-+]?\s*\d[\d,]*(?:\.\d{1,2})?)",
    re.I,
)
LAST4_PATTERN = re.compile(r"(?:visa|mastercard|mada|card|بطاقة|مدى)[^\n]{0,45}?(?:\*+|x+|•+|ending\s+in|تنتهي\s*(?:بـ|ب)?|رقم\s*)?\s*(\d{4})\b", re.I)
OCC_OPTION_SYMBOL_PATTERN = re.compile(
    r"^(?P<underlying>[A-Z]{1,6})(?P<expiry>\d{6})(?P<option_type>[CP])(?P<strike>\d{8})$"
)


@dataclass(frozen=True)
class ParsedFinancialMessage:
    operation_type: str
    description: str
    amount: Decimal | None
    currency: str | None
    transaction_date: str
    card_last4: str | None
    confidence: int
    source_text: str


def normalize(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).translate(ARABIC_DIGITS)
    # Arabic SMS frequently wraps currencies and numbers in invisible bidi
    # controls (LRM/RLM/ALM, embeddings and isolates).  They are invisible in
    # the review queue but split tokens such as ``SAR 208.50`` for regexes.
    return "".join(char for char in normalized if unicodedata.category(char) != "Cf").strip()


def is_sensitive_authentication_message(value: str) -> bool:
    """Return true for OTP/passcode messages that must never be retained."""
    return bool(OTP_PATTERN.search(normalize(value)))


def is_informational_message(value: str) -> bool:
    """Return true for balance/limit notices that do not move money."""
    return bool(INFORMATIONAL_PATTERN.search(normalize(value)))


def classify(value: str) -> str:
    text = value.casefold()
    if re.search(r"reversal|reversed|refund|عكس شراء|استرجاع مبلغ", text):
        return "Unclassified"
    transaction_text = re.sub(r"\b(?:visa|mastercard)\s+cash\s*back\b", "", text)
    if re.search(r"cashback|استرداد نقدي|استرجاع نقدي", transaction_text):
        return "Income"
    if PAYMENT_AMOUNT_PATTERN.search(text):
        return "Expense"
    if re.search(r"term deposit|fixed deposit|وديعة|مرابحة", text):
        return "Deposit"
    if re.search(r"credit card.{0,20}(?:payment|bill|settlement)|(?:سداد|تسديد).{0,40}بطاقة|بطاقة.{0,40}(?:سداد|تسديد)", text):
        return "Card payment"
    # Managed-portfolio confirmations move value from the funding account into
    # an investment asset.  They are not consumption expenses.  The funding
    # bank/card message is reconciled as the other side of the same transfer.
    if re.search(
        r"successfully invested.{0,100}portfolio wallet|"
        r"(?:تم|جرى).{0,30}(?:استثمار|إيداع|ايداع).{0,100}(?:محفظة|المحفظة)",
        text,
    ):
        return "Transfer"
    # Ejar rent receipts say the paid rent is being transferred to the
    # landlord's bank account. The underlying event is rental income; the
    # transfer sentence only describes its settlement route.
    if re.search(r"سداد المستأجر|دفعة إيجار", text):
        return "Income"
    if re.search(r"transfer|تحويل|حوالة|حواله", text):
        return "Transfer"
    if re.search(r"trade|shares?|stocks?|broker|\b(?:buy|sell) order\b|أمر\s+(?:شراء|بيع)|شراء (?:أسهم|سهم|وحدات)|بيع (?:أسهم|سهم|وحدات)|تداول|أسهم", text):
        return "Trade"
    if re.search(r"dividend|profit distributions?|distribution profits?|salary|income|deposit interest|rent|توزيع|راتب|دخل|فائدة|ايجار|إيجار|إيداع|ايداع", text):
        return "Income"
    if re.search(r"point of sale|\bpos\b|mada|مدى|payment|purchase|شراء|fee|withdraw|فاتورة|مشتريات|رسوم|سحب|خصم", text):
        return "Expense"
    return "Unclassified"


def _currency_codes(value: str) -> set[str]:
    codes = set()
    if re.search(r"USD|\$", value, re.I):
        codes.add("USD")
    if re.search(r"SAR|SR(?![A-Za-z])|ر\.?س|ريال|⃁", value, re.I):
        codes.add("SAR")
    return codes


def currency_from(value: str, amount: Decimal | None = None) -> str | None:
    """Use the currency attached to the selected amount, not another field."""
    value = BALANCE_FIELD_PATTERN.split(value, maxsplit=1)[0]
    if amount is not None:
        matched_codes: set[str] = set()
        for match in CURRENCY_AMOUNT_PATTERN.finditer(value):
            token = (match.group(1) or match.group(2)).replace(" ", "").replace(",", "")
            if Decimal(token) == amount:
                matched_codes.update(_currency_codes(match.group(0)))
        if matched_codes:
            return next(iter(matched_codes)) if len(matched_codes) == 1 else None
    codes = _currency_codes(value)
    return next(iter(codes)) if len(codes) == 1 else None


def amount_from(value: str) -> Decimal | None:
    value = BALANCE_FIELD_PATTERN.split(value, maxsplit=1)[0]
    # Bank purchase messages often contain the purchase, fee and available
    # balance in the same SMS.  Prefer the number attached to the transaction
    # verb instead of rejecting the message as ambiguous or selecting a fee.
    # Some banks insert a merchant/channel phrase between the transaction
    # verb and its currency (for example ``شراء إنترنت بـ SAR 208.50``).
    # Prefer that first transaction-attached currency amount before looking at
    # fees, statement totals, or available balances later in the SMS.
    primary = (
        BROKER_EXECUTED_AMOUNT_PATTERN.search(value)
        or REVERSED_AMOUNT_FIELD_PATTERN.search(value)
        or PAYMENT_AMOUNT_PATTERN.search(value)
        or TRANSFER_CURRENCY_AMOUNT_PATTERN.search(value)
        or TRANSACTION_CURRENCY_AMOUNT_PATTERN.search(value)
        or TRANSACTION_AMOUNT_CURRENCY_PATTERN.search(value)
        or TRANSACTION_AMOUNT_PATTERN.search(value)
    )
    if primary is not None:
        try:
            token = primary.group(1)
            if token is None and primary.re is PAYMENT_AMOUNT_PATTERN:
                token = primary.group(2)
            return Decimal(token.replace(" ", "").replace(",", ""))
        except (InvalidOperation, AttributeError):
            pass
    matches = [match.group(1) for match in AMOUNT_PATTERN.finditer(value)]
    if not matches:
        matches = [match.group(1) or match.group(2) for match in CURRENCY_AMOUNT_PATTERN.finditer(value)]
    cleaned = []
    for token in matches:
        try:
            cleaned.append(Decimal(token.replace(" ", "").replace(",", "")))
        except (InvalidOperation, AttributeError):
            continue
    return cleaned[0] if len(cleaned) == 1 else None


def amount_from_evidence(source_text: str | None, description: str | None) -> Decimal | None:
    """Read an amount from every durable representation of an imported SMS.

    Older review rows can contain a nested or partially rebuilt ``source_text``
    while their visible description still preserves the exact phone message.
    Trying both prevents a parser improvement from working only for newly
    received messages.
    """
    candidates: list[str] = []
    evidence = (source_text or "").split(" | ", 3)
    if len(evidence) == 4:
        candidates.append(evidence[3])
    elif source_text:
        candidates.append(source_text)
    description_parts = (description or "").split(" · ", 1)
    if len(description_parts) == 2:
        candidates.append(description_parts[1])
    elif description:
        candidates.append(description)
    for candidate in candidates:
        if is_sensitive_authentication_message(candidate) or is_informational_message(candidate):
            continue
        detected = amount_from(normalize(candidate))
        if detected is not None:
            return detected
    return None


def trade_metadata(value: str) -> str | None:
    side_match = re.search(r"\b(buy|sell)\b|(?:شراء|اشتراء)|(?:بيع)", value, re.I)
    if side_match is None:
        return None
    side = "SELL" if re.search(r"\bsell\b|بيع", side_match.group(0), re.I) else "BUY"
    symbol_match = re.search(r"\border\s+for\s+([A-Z][A-Z0-9.\-]{0,30})\b", value)
    excluded = {"SAR", "USD", "ETF", "BUY", "SELL"}
    symbols = [token for token in re.findall(r"\b[A-Za-z][A-Za-z0-9.\-]{1,30}\b", value)
               if token.upper() not in excluded and token == token.upper()]
    symbol = symbol_match.group(1) if symbol_match else next((token for token in symbols if 1 <= len(token) <= 31), None)
    quantity_match = (re.search(r"(?:quantity|qty|كمية|عدد)\s*[:=]?\s*(\d+(?:\.\d+)?)", value, re.I)
                      or re.search(r"(\d+(?:\.\d+)?)\s*(?:shares?|units?|أسهم|سهم|وحدات|وحدة)", value, re.I))
    price_match = (re.search(r"(?:price(?:\s+of)?|سعر)\s*[:=@]?\s*(\d+(?:\.\d+)?)", value, re.I)
                   or re.search(r"@\s*(\d+(?:\.\d+)?)", value))
    parts = [f"side={side}"]
    if symbol:
        parts.append(f"symbol={symbol}")
        option_match = OCC_OPTION_SYMBOL_PATTERN.fullmatch(symbol.upper())
        if option_match:
            option_type = "CALL" if option_match.group("option_type") == "C" else "PUT"
            if side == "SELL" and option_type == "CALL":
                parts.append("strategy=COVERED_CALL")
            parts.extend((
                "instrument=OPTION",
                f"option_type={option_type}",
                "contract_size=100",
            ))
    if quantity_match:
        parts.append(f"quantity={quantity_match.group(1)}")
    if price_match:
        parts.append(f"price={price_match.group(1)}")
    return " | ".join(parts)


@dataclass(frozen=True)
class SnbCapitalExecution:
    order: str
    portfolio: str
    symbol: str
    side: str
    quantity: Decimal
    price: Decimal
    commission: Decimal | None
    vat: Decimal | None
    partial: bool

    @property
    def key(self) -> tuple[str, str]:
        return self.portfolio, self.order

    def metadata(self) -> str:
        fields = [
            f"side={self.side}", f"symbol={self.symbol}",
            f"quantity={self.quantity:f}", f"price={self.price:f}",
            f"order={self.order}", f"portfolio_last4={self.portfolio[-4:]}",
            f"execution={'PARTIAL' if self.partial else 'FINAL'}",
        ]
        if self.commission is not None:
            fields.append(f"commission={self.commission:f}")
        if self.vat is not None:
            fields.append(f"commission_vat={self.vat:f}")
        return " | ".join(fields)


def snb_capital_execution(sender: str, body: str) -> SnbCapitalExecution | None:
    if sender_group(sender) != "snbcapital":
        return None
    text = normalize(body)
    order = re.search(r"تم\s+تنفيذ\s+أمر\s+(شراء|بيع)\s+رقم\s*[:.]?\s*(\d{8,24})", text)
    portfolio = re.search(r"(?:رقم\s+)?المحفظة\s*[:：]?\s*(\d{5,24})", text)
    symbol = re.search(r"(?:للرمز|الرمز)\s*[:：]?\s*(\d{4})(?!\d)", text)

    def decimal_field(label: str) -> Decimal | None:
        match = re.search(label + r"\s*[:：]?\s*(\d[\d,]*(?:\.\d+)?)", text)
        return Decimal(match[1].replace(",", "")) if match else None

    quantity = decimal_field(r"(?:ال)?كمية(?:\s+المنفذة)?")
    price = decimal_field(r"سعر\s*التنفيذ")
    if not order or not portfolio or not symbol or not quantity or not price:
        return None
    return SnbCapitalExecution(
        order=order[2], portfolio=portfolio[1], symbol=symbol[1],
        side="BUY" if order[1] == "شراء" else "SELL", quantity=quantity, price=price,
        commission=decimal_field(r"(?:ال)?عمولة"), vat=decimal_field(r"ضريبة\s+القيمة\s+المضافة"),
        partial=bool(re.search(r"تنفيذ\s+جزئي|تم\s+تنفيذ\s+جزء", text)),
    )


def parse_financial_message(sender: str, body: str, received_at: datetime) -> ParsedFinancialMessage | None:
    # Keep the exact sender ID visible in Google Messages. Categorization and
    # alias matching are separate metadata and must never rename the evidence.
    raw_sender, raw_body = sender.strip(), body.strip()
    clean_sender, clean_body = normalize(raw_sender), normalize(raw_body)
    if (
        is_sensitive_authentication_message(clean_body)
        or is_informational_message(clean_body)
        or not FINANCIAL_PATTERN.search(clean_body)
    ):
        return None
    # Alternative-investment and rental platforms also send marketing,
    # contract, and renewal notices. Keep only messages carrying an actual
    # monetary amount so administrative notices never become review operations,
    # while real distributions and rent receipts remain importable.
    detected_amount = amount_from(clean_body)
    if sender_category(sender) in {"ALTERNATIVE_INVESTMENT", "RENTAL_PLATFORM"} and detected_amount is None:
        return None
    # The final Filled notification contains the executed quantity. Importing
    # an earlier partial notification as well would double-count the order.
    if re.search(r"\bPartially Filled\b", clean_body, re.I):
        return None
    execution = snb_capital_execution(raw_sender, clean_body)
    operation_type = "Trade" if execution else classify(clean_body)
    if sender_group(raw_sender) == "snbcapital" and execution is None and "cash dividends" in clean_body.lower():
        operation_type = "Income"
    amount = detected_amount
    # Saudi broker notifications already provide the exact net/gross executed
    # cash after commission and VAT. Prefer it over quantity x price.
    if operation_type == "Trade" and BROKER_EXECUTED_AMOUNT_PATTERN.search(clean_body) is None:
        quantity_match = re.search(r"(?:quantity|qty|(?:ال)?كمية(?:\s+المنفذة)?|عدد)\s*[:=]?\s*(\d+(?:\.\d+)?)", clean_body, re.I)
        price_match = re.search(r"(?:price(?:\s+of)?|سعر(?:\s+التنفيذ)?)\s*[:=@]?\s*(\d+(?:\.\d+)?)", clean_body, re.I)
        if quantity_match and price_match:
            quantity = Decimal(quantity_match.group(1))
            price = Decimal(price_match.group(1))
            metadata = trade_metadata(clean_body) or ""
            contract_size = Decimal("100") if "instrument=OPTION" in metadata else Decimal("1")
            amount = (quantity * price * contract_size).quantize(Decimal("0.0001"))
    if operation_type == "Unclassified" and amount is None:
        return None
    currency = currency_from(clean_body, amount)
    # Prefer an explicitly masked card number.  Some Arabic payment messages
    # put the transaction amount immediately after the word "بطاقة", which
    # must not be mistaken for the card's last four digits.
    card_match = re.search(
        r"(?:visa|mastercard|mada|card|بطاقة|مدى)[^\n]{0,70}?(\d{4})\s*\*+",
        clean_body,
        re.I,
    ) or LAST4_PATTERN.search(clean_body)
    card_last4 = card_match.group(1) if card_match else None
    signals = sum((amount is not None, operation_type != "Unclassified", currency is not None, card_last4 is not None))
    local_time = received_at.astimezone()
    # Parsing uses normalized text, but the review evidence must remain exactly
    # as received from the phone. Never rewrite or paraphrase the SMS body.
    source_text = f"{local_time.isoformat(timespec='minutes')} | {raw_sender} | {sender_category(sender)} | {raw_body}"
    description = f"{raw_sender} · {raw_body}"
    if operation_type == "Trade" and (metadata := execution.metadata() if execution else trade_metadata(clean_body)):
        description = f"{description} | {metadata}"
    return ParsedFinancialMessage(
        operation_type=operation_type,
        description=description,
        amount=amount,
        currency=currency,
        transaction_date=local_time.isoformat(timespec="minutes"),
        card_last4=card_last4,
        confidence=min(96, 45 + signals * 13),
        source_text=source_text,
    )
