from __future__ import annotations

import hashlib
import html
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

# Fast skip patterns for non-transaction noise (saves OpenRouter tokens)
NOISE_SUBJECT_RE = re.compile(
    r"\b("
    r"otp|one[- ]time password|verification code|login alert|password reset|"
    r"new sign[- ]?in|welcome to|newsletter|exclusive offer|pre[- ]?approved|"
    r"cashback offer|flat \d+%|up to \d+% off|survey|feedback|webinar|unsubscribe"
    r")\b",
    re.IGNORECASE,
)

# Finance-signal keywords used to decide whether an unmatched email merits an LLM fallback call
FINANCE_SIGNAL_RE = re.compile(
    r"("
    r"rs\.?|inr|₹|rupees?|\$|usd|dollars?|€|eur|euros?|£|gbp|pounds?|"
    r"debited|credited|spent|purchase|transaction|payment|paid|upi|neft|imps|rtgs|"
    r"total\s+(?:amount\s+)?due|amount\s+payable|statement|bill|invoice|overdue|reminder|"
    r"due\s+date|payment\s+due|minimum\s+(?:amount\s+)?due|maintenance|upkeep|rent|charges?|"
    r"sip|mutual\s+fund|allotted|redemption|dividend|emi|auto[- ]?debit|auto[- ]?pay|e[- ]?mandate|standing\s+instruction|\bnach\b|credit\s+card|debit\s+card|"
    r"account\s+ending|a/c"
    r")",
    re.IGNORECASE,
)

BILL_SIGNAL_RE = re.compile(
    r"("
    r"total\s+(?:amount\s+)?due|minimum\s+(?:amount\s+)?due|min\.?\s+due|"
    r"payment\s+reminder|bill\s+reminder|statement\s+generated|e[- ]?statement|"
    r"amount\s+payable|total\s+outstanding|due\s+date|payment\s+due\s+(?:on|by|date)|"
    r"electricity\s+bill|broadband\s+bill|water\s+bill|gas\s+bill|emi\s+due"
    r")",
    re.IGNORECASE,
)

INVESTMENT_SIGNAL_RE = re.compile(
    r"("
    r"\bsip\b|mutual\s+fund|units?\s+allotted|nav\s+of|folio|demat|equity|etf|"
    r"indstocks|ind\s+stocks|indmoney|\bmf\b|amc\b|"
    r"zerodha|groww|kuvera|coin\s+by|upstox|angel\s+one|ppf|nps|fixed\s+deposit|\bfd\b|"
    r"recurring\s+deposit|stock\s+purchase|order\s+executed.*(?:buy|shares)"
    r")",
    re.IGNORECASE,
)

BILL_PAYMENT_SIGNAL_RE = re.compile(
    r"("
    r"credit\s+card\s+payment|card\s+bill\s+payment|payment\s+received\s+(?:towards|for)|"
    r"payment\s+(?:success\s+)?acknowledg|thank\s+you\s+for\s+(?:your\s+)?payment|"
    r"bill\s+payment\s+(?:successful|confirmed)|paid\s+towards.*(?:card|bill)|"
    r"sbi\s+cards?\s+and\s+pay|cred\s+club|cheq\s+payment|bbps"
    r")",
    re.IGNORECASE,
)

TRANSFER_SIGNAL_RE = re.compile(
    r"("
    r"self[- ]?transfer|transfer\s+to\s+own|to\s+self\b|own\s+a/c|own\s+account|"
    r"fund\s+transfer\s+to\s+(?:joint|own|self)|joint\s+account\s+transfer|"
    r"internal\s+transfer|wallet\s+load|top[- ]?up|moved\s+to\s+(?:your|own|joint)|"
    r"transferred\s+to\s+(?:your|own|self|joint)|neft.*self|imps.*self|upi.*self"
    r")",
    re.IGNORECASE,
)

AMT_PATTERN = r"(?:₹|rs\.?|inr|usd|\$|eur|€|gbp|£)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)"
AMT_RE = re.compile(AMT_PATTERN, re.IGNORECASE)

AVAILABLE_BALANCE_RES = [
    re.compile(
        r"(?:available\s+(?:account\s+)?balance|avail\.?\s*bal(?:ance)?|avl\.?\s*bal(?:ance)?|"
        r"current\s+balance|closing\s+balance|updated\s+balance|clear\s+balance|"
        r"balance\s+in\s+your\s+account(?:\s+is)?|available\s+credit\s+limit|avail\.?\s*limit)"
        r"[^0-9₹\$€£]{0,30}" + AMT_PATTERN,
        re.IGNORECASE,
    ),
]

TOTAL_DUE_RES = [
    re.compile(
        r"(?:total\s+(?:amount\s+)?due|total\s+outstanding|total\s+balance\s+due|"
        r"total\s+payable|amount\s+payable|bill\s+amount|statement\s+amount|"
        r"current\s+bill\s+amount|net\s+amount\s+due)\s*[:\-–=]?\s*" + AMT_PATTERN,
        re.IGNORECASE,
    ),
    re.compile(
        AMT_PATTERN + r"\s*(?:is\s+)?(?:the\s+)?(?:total\s+(?:amount\s+)?due|total\s+payable)",
        re.IGNORECASE,
    ),
]

MIN_DUE_RES = [
    re.compile(
        r"(?:minimum\s+(?:amount\s+)?due|min\.?\s+(?:amount\s+)?due|minimum\s+payment)"
        r"\s*[:\-–=]?\s*" + AMT_PATTERN,
        re.IGNORECASE,
    ),
]

DUE_DATE_RES = [
    re.compile(
        r"(?:payment\s+due\s+(?:date|on|by)|due\s+(?:date|on|by)|pay\s+by|last\s+date(?:\s+to\s+pay)?)"
        r"\s*[:\-–]?\s*"
        r"([0-9]{1,2}[\-\/\s](?:[A-Za-z]{3,9}|[0-9]{1,2})[\-\/\s][0-9]{2,4}|[0-9]{4}\-[0-9]{2}\-[0-9]{2})",
        re.IGNORECASE,
    ),
]

TXN_DATE_RES = [
    re.compile(
        r"\bon\s+([0-9]{1,2}[\-\/\s](?:[A-Za-z]{3,9}|[0-9]{1,2})[\-\/\s][0-9]{2,4}|[0-9]{4}\-[0-9]{2}\-[0-9]{2})",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bdate\s*[:\-]?\s*([0-9]{1,2}[\-\/\s](?:[A-Za-z]{3,9}|[0-9]{1,2})[\-\/\s][0-9]{2,4}|[0-9]{4}\-[0-9]{2}\-[0-9]{2})",
        re.IGNORECASE,
    ),
]

TXN_TIME_RES = [
    re.compile(r"\bat\s+([0-2]?\d:[0-5]\d(?::[0-5]\d)?\s*(?:[AaPp][Mm])?)\b"),
    re.compile(r"\b([0-2]?\d:[0-5]\d(?::[0-5]\d)?\s*[AaPp][Mm])\b"),
    re.compile(r"\b([0-2]\d:[0-5]\d:[0-5]\d)\s*(?:IST|UTC|GMT)?\b", re.IGNORECASE),
]

ACCOUNT_ID_RES = [
    re.compile(
        r"(?:card|account|a/c|acct|ending|no\.?)\s*(?:ending(?:\s+with|\s+in)?|number|no\.?)?\s*[:\-]?\s*[xX\*\.]{0,8}(\d{4})\b",
        re.IGNORECASE,
    ),
    re.compile(r"[xX\*]{2,}(\d{4})\b"),
]

REF_ID_RE = re.compile(
    r"(?:utr|ref(?:erence)?(?:\s*no\.?|\s*id|\s*number)?|txn\s*id|rrn|order\s*id|folio)\s*[:\-#]?\s*([A-Za-z0-9]{6,28})",
    re.IGNORECASE,
)

MERCHANT_RES = [
    re.compile(r"(?:merchant|payee|beneficiary|biller)\s*[:\-]\s*([^\n,;]{2,48})", re.IGNORECASE),
    re.compile(
        r"\bat\s+([A-Za-z0-9][A-Za-z0-9\s&\.\-_@\/]{1,42}?)"
        r"(?=\s+(?:on|via|ref|utr|avl|avail|if\s+not|for\s+any|dated|using|from)\b|[\.,;\n]|$)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:\bto\b|\btowards\b|\binfo\s*:\s*|\bvpa\s*)\s+"
        r"(?!(?:inform|update|notify|confirm|let|advise|remind|your|the|a/c|account|card|check|view|pay|manage)\b)"
        r"([A-Za-z0-9][A-Za-z0-9\s&\.\-_@\/]{1,42}?)"
        r"(?=\s+(?:on|via|ref|utr|avl|avail|if\s+not|for\s+any|dated|using)\b|[\.,;\n]|$)",
        re.IGNORECASE,
    ),
]

AUTOPAY_RE = re.compile(
    r"\b("
    r"auto[- ]?pay|auto[- ]?debit(?:ed)?|e[- ]?mandate|standing\s+instruction(?:s)?|"
    r"nach(?:\s+mandate)?|si\s+(?:debit|executed|processed|payment)|recurring\s+(?:payment|debit|charge)"
    r")\b",
    re.IGNORECASE,
)

AUTOPAY_PRE_DEBIT_RE = re.compile(
    r"\b("
    r"pre[- ]?debit|upcoming\s+(?:auto[- ]?pay|mandate|debit)|will\s+be\s+debited|"
    r"scheduled\s+to\s+be\s+debited|mandate\s+notification"
    r")\b",
    re.IGNORECASE,
)

DEBIT_RE = re.compile(
    r"\b(debited|spent|purchase(?:d)?|charged|withdrawn|paid|sent|auto[- ]?debit(?:ed)?|"
    r"auto[- ]?pay\s+(?:executed|processed|successful|completed|paid)|e[- ]?mandate\s+(?:executed|debited|processed)|"
    r"standing\s+instruction\s+(?:executed|debited|processed)|nach\s+(?:debit|debited|processed)|"
    r"deducted|payment\s+of|order\s+executed)\b",
    re.IGNORECASE,
)
CREDIT_RE = re.compile(
    r"\b(credited|received|refund(?:ed)?|cashback|salary|deposit(?:ed)?|dividend|reversal)\b",
    re.IGNORECASE,
)
INCOME_SIGNAL_RE = re.compile(
    r"\b(salary|payroll|dividend|stipend|pension|bonus|interest\s+credited|freelance|wages?)\b",
    re.IGNORECASE,
)

DATE_FORMATS = (
    "%Y-%m-%d",
    "%d-%m-%Y",
    "%d/%m/%Y",
    "%d-%m-%y",
    "%d/%m/%y",
    "%d-%b-%Y",
    "%d %b %Y",
    "%d-%b-%y",
    "%d %b %y",
    "%d-%B-%Y",
    "%d %B %Y",
    "%d-%B-%y",
    "%d %B %y",
    "%b %d, %Y",
    "%B %d, %Y",
    "%Y/%m/%d",
)

CATEGORY_KEYWORDS: list[tuple[str, list[str]]] = [
    ("Groceries", ["bigbasket", "blinkit", "zepto", "instamart", "dmart", "grocery", "supermarket", "fresh", "nature's basket", "more retail"]),
    ("Dining", ["swiggy", "zomato", "restaurant", "cafe", "starbucks", "mcdonald", "kfc", "domino", "pizza", "bakery", "dining"]),
    ("Utilities", ["bescom", "electricity", "power", "water", "gas", "indane", "hp gas", "airtel", "jio", "act fibernet", "broadband", "tata power", "adani electricity", "mseb"]),
    ("Transport", ["uber", "ola", "rapido", "metro", "irctc", "indigo", "air india", "makemytrip", "petrol", "fuel", "shell", "hpcl", "bpcl", "fastag", "parking"]),
    ("Shopping", ["amazon", "flipkart", "myntra", "ajio", "nykaa", "ikea", "croma", "reliance digital", "apple", "decathlon"]),
    ("Healthcare", ["apollo", "pharmeasy", "1mg", "medplus", "hospital", "clinic", "pharmacy", "diagnostics", "doctor", "dental"]),
    ("Rent & Home", ["rent", "nobroker", "society", "maintenance", "urban company", "mygate", "appliance", "furniture"]),
    ("Subscriptions", ["netflix", "spotify", "prime", "youtube", "hotstar", "icloud", "google one", "chatgpt", "openai", "subscription"]),
    ("Investments", ["sip", "mutual fund", "zerodha", "groww", "kuvera", "coin", "upstox", "nps", "ppf", "equity", "etf", "dividend"]),
    ("Salary", ["salary", "payroll", "wages"]),
]


@dataclass
class ParsedTransaction:
    txn_date: str
    amount: float
    currency: str = "INR"
    direction: str = "debit"
    category_type: str = "expense"
    category: str = "General"
    merchant: str = ""
    description: str = ""
    reference_id: str = ""
    account_identifier: str = ""
    institution: str = ""
    txn_time: str = ""
    available_balance: float | None = None
    parse_method: str = "regex"
    confidence: float = 0.85


@dataclass
class ParsedBill:
    biller_name: str
    total_amount_due: float
    due_date: str
    minimum_amount_due: float | None = None
    currency: str = "INR"
    bill_type: str = "credit_card"
    account_identifier: str = ""
    statement_key: str = ""
    autopay_date: str = ""
    parse_method: str = "regex"
    confidence: float = 0.85


@dataclass
class ParseResult:
    kind: str  # "transaction" | "bill" | "skip" | "unknown"
    transaction: ParsedTransaction | None = None
    bill: ParsedBill | None = None
    reason: str = ""
    parse_method: str = "none"
    llm_model: str = ""
    llm_tokens: int = 0
    extra: dict[str, Any] = field(default_factory=dict)


def strip_html(raw: str) -> str:
    if not raw:
        return ""
    if "<" not in raw:
        return html.unescape(raw)
    text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", raw)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</(p|div|tr|li|h[1-6])>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def detect_currency(text: str, default: str = "INR") -> str:
    if re.search(r"₹|\brs\.?\b|\binr\b", text, re.IGNORECASE):
        return "INR"
    if re.search(r"\busd\b|\$", text, re.IGNORECASE):
        return "USD"
    if re.search(r"\beur\b|€", text, re.IGNORECASE):
        return "EUR"
    if re.search(r"\bgbp\b|£", text, re.IGNORECASE):
        return "GBP"
    return default


def parse_amount(raw: str) -> float | None:
    try:
        val = float(raw.replace(",", "").strip())
        return round(val, 2) if val > 0 else None
    except ValueError:
        return None


def extract_available_balance(text: str) -> float | None:
    """Extract current/available account balance or available credit limit from email text."""
    if not text:
        return None
    for rx in AVAILABLE_BALANCE_RES:
        m = rx.search(text)
        if m:
            try:
                val = round(float(m.group(1).replace(",", "").strip()), 2)
                if val >= 0:
                    return val
            except ValueError:
                continue
    return None


def parse_date(raw: str) -> str | None:
    if not raw:
        return None
    cleaned = re.sub(r"\s+", " ", raw.strip().rstrip(".,;"))
    cleaned = re.sub(r"(\d+)(st|nd|rd|th)\b", r"\1", cleaned, flags=re.IGNORECASE)
    for fmt in DATE_FORMATS:
        try:
            dt = datetime.strptime(cleaned, fmt)
            return dt.date().isoformat()
        except ValueError:
            continue
    return None


def parse_time(text: str) -> str:
    """Extract normalized 24-hour HH:MM transaction time from email text."""
    if not text:
        return ""
    for rx in TXN_TIME_RES:
        m = rx.search(text)
        if not m:
            continue
        raw = re.sub(r"\s+", " ", m.group(1).strip().upper())
        for fmt in ("%I:%M:%S %p", "%I:%M %p", "%I:%M:%S%p", "%I:%M%p", "%H:%M:%S", "%H:%M"):
            try:
                return datetime.strptime(raw, fmt).strftime("%H:%M")
            except ValueError:
                continue
    return ""


def guess_institution(sender: str, text: str) -> str:
    combined = f"{sender} {text}".lower()
    known = [
        ("hdfc", "HDFC Bank"),
        ("icici", "ICICI Bank"),
        ("sbi", "SBI"),
        ("axis", "Axis Bank"),
        ("kotak", "Kotak Bank"),
        ("idfc", "IDFC FIRST"),
        ("amex", "American Express"),
        ("american express", "American Express"),
        ("citibank", "Citibank"),
        ("hsbc", "HSBC"),
        ("indusind", "IndusInd"),
        ("onecard", "OneCard"),
        ("zerodha", "Zerodha"),
        ("groww", "Groww"),
        ("kuvera", "Kuvera"),
        ("paytm", "Paytm"),
        ("phonepe", "PhonePe"),
        ("cred", "CRED"),
        ("bescom", "BESCOM"),
        ("tata power", "Tata Power"),
        ("adani", "Adani Electricity"),
        ("airtel", "Airtel"),
        ("jio", "Jio"),
        ("act fibernet", "ACT Fibernet"),
        ("chase", "Chase"),
    ]
    for needle, label in known:
        if needle in combined:
            return label
    return ""


def guess_category(text: str, category_type: str = "expense") -> str:
    if category_type == "investment":
        return "Investments"
    if category_type == "self_transfer":
        return "Transfer"
    if category_type == "bill_payment":
        return "Bill Payment"
    if category_type == "credit":
        return "Credit"
    if category_type == "refunded":
        return "Refunded"
    low = text.lower()
    for category, keywords in CATEGORY_KEYWORDS:
        if any(kw in low for kw in keywords):
            return category
    if category_type == "income":
        return "Income"
    return "General"


def _extract_account_id(text: str) -> str:
    for rx in ACCOUNT_ID_RES:
        m = rx.search(text)
        if m:
            return m.group(1)
    return ""


def _extract_ref(text: str) -> str:
    m = REF_ID_RE.search(text)
    return m.group(1) if m else ""


def is_noise_email(subject: str, body: str) -> bool:
    if NOISE_SUBJECT_RE.search(subject or ""):
        # Make sure a genuine "total amount due" or "debited" statement isn't mistakenly dropped
        if not (re.search(r"debited|total\s+(?:amount\s+)?due", body or "", re.IGNORECASE)):
            return True
    return False


def has_finance_signal(subject: str, body: str) -> bool:
    return bool(FINANCE_SIGNAL_RE.search(f"{subject}\n{body}"))


def compute_txn_dedup_hash(
    account_id: int | None,
    txn_date: str,
    amount: float,
    direction: str,
    merchant: str,
    reference_id: str,
) -> str:
    if reference_id:
        key = f"ref|{account_id or 0}|{reference_id.lower()}|{amount:.2f}|{direction}"
    else:
        norm_merchant = re.sub(r"[^a-z0-9]+", "", (merchant or "").lower())[:24]
        key = f"fuzzy|{account_id or 0}|{txn_date}|{amount:.2f}|{direction}|{norm_merchant}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]


def compute_bill_dedup_hash(
    biller_name: str,
    account_identifier: str,
    due_date: str,
    total_amount_due: float,
) -> str:
    norm_biller = re.sub(r"[^a-z0-9]+", "", (biller_name or "").lower())[:32]
    norm_id = re.sub(r"[^a-z0-9]+", "", (account_identifier or "").lower())[:16]
    key = f"bill|{norm_biller}|{norm_id}|{due_date}|{total_amount_due:.2f}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]


def parse_bill_regex(sender: str, subject: str, body: str, default_currency: str = "INR") -> ParsedBill | None:
    text = f"{subject}\n{body}"
    if not BILL_SIGNAL_RE.search(text):
        return None
    # Do not confuse a completed bill payment confirmation with a due reminder
    if BILL_PAYMENT_SIGNAL_RE.search(subject or "") and not re.search(
        r"total\s+(?:amount\s+)?due", text, re.IGNORECASE
    ):
        return None

    total_due: float | None = None
    for rx in TOTAL_DUE_RES:
        m = rx.search(text)
        if m:
            total_due = parse_amount(m.group(1))
            if total_due:
                break

    min_due: float | None = None
    for rx in MIN_DUE_RES:
        m = rx.search(text)
        if m:
            min_due = parse_amount(m.group(1))
            break

    due_date: str | None = None
    for rx in DUE_DATE_RES:
        m = rx.search(text)
        if m:
            due_date = parse_date(m.group(1))
            if due_date:
                break

    # Safety: NEVER fall back to minimum_amount_due as total_amount_due!
    if total_due is None or due_date is None:
        return None
    if min_due is not None and abs(total_due - min_due) < 0.01 and total_due < 500:
        # Suspicious match — let LLM fallback verify rather than alerting the wrong number
        return None

    institution = guess_institution(sender, text)
    acct_id = _extract_account_id(text)
    low = text.lower()
    if any(w in low for w in ["credit card", "card ending", "card statement", "statement balance"]):
        bill_type = "credit_card"
        biller_name = f"{institution} Credit Card" if institution else "Credit Card Bill"
    elif any(w in low for w in ["emi", "loan"]):
        bill_type = "loan"
        biller_name = f"{institution} Loan EMI" if institution else "Loan EMI"
    elif any(w in low for w in ["electricity", "power", "bescom", "water", "gas", "broadband", "airtel", "jio", "fibernet"]):
        bill_type = "utility"
        biller_name = f"{institution} Bill" if institution else "Utility Bill"
    elif any(w in low for w in ["subscription", "renewal", "membership"]):
        bill_type = "subscription"
        biller_name = f"{institution} Subscription" if institution else (subject[:40].strip() or "Subscription")
    else:
        bill_type = "other"
        biller_name = institution or subject[:40].strip() or "Bill Reminder"

    if acct_id and bill_type == "credit_card" and acct_id not in biller_name:
        biller_name = f"{biller_name} {acct_id}"

    return ParsedBill(
        biller_name=biller_name,
        total_amount_due=total_due,
        minimum_amount_due=min_due,
        due_date=due_date,
        currency=detect_currency(text, default_currency),
        bill_type=bill_type,
        account_identifier=acct_id,
        statement_key=due_date[:7],
        parse_method="regex",
        confidence=0.9,
    )


def parse_transaction_regex(
    sender: str,
    subject: str,
    body: str,
    fallback_date: str | None = None,
    default_currency: str = "INR",
) -> ParsedTransaction | None:
    text = f"{subject}\n{body}"

    # Skip upcoming/pre-debit autopay notifications so they don't double-count before charging
    if AUTOPAY_RE.search(text) and AUTOPAY_PRE_DEBIT_RE.search(text) and not re.search(
        r"\b(has\s+been\s+debited|was\s+debited|successfully\s+(?:paid|debited|processed)|executed\s+successfully)\b",
        text,
        re.IGNORECASE,
    ):
        return None

    # Avoid parsing pure statement/bill reminder emails as debits
    if BILL_SIGNAL_RE.search(text) and not DEBIT_RE.search(subject or "") and not BILL_PAYMENT_SIGNAL_RE.search(text) and not AUTOPAY_RE.search(text):
        return None

    amt_match = AMT_RE.search(text)
    if not amt_match:
        return None
    amount = parse_amount(amt_match.group(1))
    if amount is None:
        return None

    # Determine direction
    is_autopay = bool(AUTOPAY_RE.search(text))
    is_debit = bool(DEBIT_RE.search(text)) or (
        is_autopay and bool(re.search(r"\b(executed|processed|successful|completed|debited|charged|paid)\b", text, re.IGNORECASE))
    )
    is_credit = bool(CREDIT_RE.search(text))
    if BILL_PAYMENT_SIGNAL_RE.search(text):
        direction = "debit"
        category_type = "bill_payment"
    elif INVESTMENT_SIGNAL_RE.search(text):
        direction = "credit" if "dividend" in text.lower() or "redemption" in text.lower() else "debit"
        category_type = "income" if direction == "credit" else "investment"
    elif TRANSFER_SIGNAL_RE.search(text):
        direction = "credit" if (is_credit and not is_debit) else "debit"
        category_type = "self_transfer"
    elif is_debit:
        direction = "debit"
        category_type = "expense"
    elif is_credit:
        direction = "credit"
        category_type = "income" if INCOME_SIGNAL_RE.search(text) else "credit"
    else:
        return None

    txn_date = None
    for rx in TXN_DATE_RES:
        m = rx.search(text)
        if m:
            txn_date = parse_date(m.group(1))
            if txn_date:
                break
    if not txn_date:
        txn_date = fallback_date or datetime.now().date().isoformat()

    merchant = ""
    for rx in MERCHANT_RES:
        m = rx.search(text)
        if m:
            cand = re.sub(r"\s+", " ", m.group(1)).strip(" .,-:")
            if cand and len(cand) >= 2 and cand.lower() not in ("your", "the", "a/c", "account", "card"):
                merchant = cand[:60]
                break

    institution = guess_institution(sender, text)
    if not merchant:
        merchant = institution or subject[:48].strip() or "Transaction"

    category = guess_category(f"{merchant} {subject} {body}", category_type)
    if is_autopay and category == "General" and category_type == "expense":
        category = "Subscriptions"
    desc = subject[:140].strip()
    if is_autopay and "autopay" not in desc.lower():
        desc = f"[Autopay] {desc}"[:160]

    return ParsedTransaction(
        txn_date=txn_date,
        txn_time=parse_time(text),
        amount=amount,
        currency=detect_currency(text, default_currency),
        direction=direction,
        category_type=category_type,
        category=category,
        merchant=merchant,
        description=desc,
        reference_id=_extract_ref(text),
        account_identifier=_extract_account_id(text),
        institution=institution,
        available_balance=extract_available_balance(text),
        parse_method="regex",
        confidence=0.85,
    )


def _split_filter_tokens(raw: str) -> list[str]:
    return [tok.strip().lower() for tok in re.split(r"[,;\n]+", raw or "") if tok.strip()]


def email_matches_filters(
    subject: str,
    body: str,
    subject_filter: str = "",
    body_filter: str = "",
    filter_match: str = "any",
) -> bool:
    """Match an email against optional subject and/or body keyword filters.

    - Each filter accepts comma-separated keywords (matches if ANY token appears).
    - If only subject_filter is provided, checks subject only.
    - If only body_filter is provided, checks cleaned body only.
    - If both are provided, `filter_match == 'all'` requires both to match; `'any'` accepts either.
    - If neither is provided, returns True (no filter constraint).
    """
    subj_tokens = _split_filter_tokens(subject_filter)
    body_tokens = _split_filter_tokens(body_filter)
    if not subj_tokens and not body_tokens:
        return True
    subj_low = (subject or "").lower()
    body_low = strip_html(body or "").lower()
    subj_ok = any(tok in subj_low for tok in subj_tokens) if subj_tokens else None
    body_ok = any(tok in body_low for tok in body_tokens) if body_tokens else None
    if subj_ok is not None and body_ok is not None:
        return (subj_ok and body_ok) if filter_match == "all" else (subj_ok or body_ok)
    return bool(subj_ok if subj_ok is not None else body_ok)


_REDOS_RISK_RE = re.compile(r"\([^)]*[+*][^)]*\)[+*]|\{[0-9]{3,}")


def safe_compile_regex(pattern: str) -> re.Pattern[str] | None:
    """Compile a user/LLM-supplied regex with basic safety checks."""
    if not pattern or not isinstance(pattern, str) or len(pattern) > 320:
        return None
    if _REDOS_RISK_RE.search(pattern):
        return None
    try:
        return re.compile(pattern, re.IGNORECASE | re.DOTALL)
    except re.error:
        return None


def _extract_group(pattern: str, text: str) -> str:
    rx = safe_compile_regex(pattern)
    if not rx:
        return ""
    m = rx.search(text)
    if not m:
        return ""
    val = m.group(1) if m.lastindex and m.lastindex >= 1 else m.group(0)
    return re.sub(r"\s+", " ", (val or "").strip())


def apply_single_learned_rule(
    rule: dict[str, Any],
    sender: str,
    subject: str,
    body: str,
    fallback_date: str | None = None,
    default_currency: str = "INR",
) -> ParseResult | None:
    """Try applying one learned regex rule dict to an email; returns ParseResult or None."""
    import json

    clean_body = strip_html(body)
    text = f"{subject}\n{clean_body}"

    sender_pat = str(rule.get("sender_pattern") or "").strip()
    if sender_pat:
        srx = safe_compile_regex(sender_pat)
        if not srx or not srx.search(sender or ""):
            return None

    match_pat = str(rule.get("match_pattern") or "").strip()
    mrx = safe_compile_regex(match_pat)
    if not mrx or not mrx.search(text):
        return None

    try:
        patterns = rule.get("patterns_json")
        if isinstance(patterns, str):
            patterns = json.loads(patterns)
        fixed = rule.get("fixed_fields_json") or {}
        if isinstance(fixed, str):
            fixed = json.loads(fixed)
    except Exception:
        return None
    if not isinstance(patterns, dict):
        return None
    if not isinstance(fixed, dict):
        fixed = {}

    kind = str(rule.get("kind") or "transaction").lower()
    if kind == "bill":
        raw_total = _extract_group(str(patterns.get("total_amount_due") or ""), text)
        total = parse_amount(raw_total) if raw_total else None
        raw_due = _extract_group(str(patterns.get("due_date") or ""), text)
        due_date = parse_date(raw_due) if raw_due else None
        if not total or not due_date:
            return None
        raw_min = _extract_group(str(patterns.get("minimum_amount_due") or ""), text)
        min_due = parse_amount(raw_min) if raw_min else None
        # Safety: never allow minimum due to equal suspiciously small total due
        if min_due is not None and abs(total - min_due) < 0.01 and total < 500:
            return None
        biller = (
            _extract_group(str(patterns.get("biller_name") or ""), text)
            or str(fixed.get("biller_name") or "")
            or guess_institution(sender, text)
            or subject[:48].strip()
        )
        acct_id = _extract_group(str(patterns.get("account_identifier") or ""), text) or str(
            fixed.get("account_identifier") or ""
        )
        bill_type = str(fixed.get("bill_type") or "credit_card").lower()
        if bill_type not in ("credit_card", "utility", "loan", "subscription", "other"):
            bill_type = "other"
        return ParseResult(
            kind="bill",
            bill=ParsedBill(
                biller_name=biller[:80],
                total_amount_due=total,
                minimum_amount_due=min_due,
                due_date=due_date,
                currency=str(fixed.get("currency") or detect_currency(text, default_currency)).upper(),
                bill_type=bill_type,
                account_identifier=acct_id[:24],
                statement_key=due_date[:7],
                parse_method="learned_regex",
                confidence=0.9,
            ),
            parse_method="learned_regex",
            extra={"matched_rule_id": rule.get("id"), "rule_name": rule.get("name")},
        )

    raw_amt = _extract_group(str(patterns.get("amount") or ""), text)
    amount = parse_amount(raw_amt) if raw_amt else None
    if not amount:
        return None
    raw_date = _extract_group(str(patterns.get("txn_date") or ""), text)
    txn_date = parse_date(raw_date) if raw_date else (fallback_date or datetime.now().date().isoformat())
    direction = str(fixed.get("direction") or "").lower()
    if direction not in ("debit", "credit"):
        direction = "credit" if CREDIT_RE.search(text) and not DEBIT_RE.search(text) else "debit"
    cat_type = str(fixed.get("category_type") or "").lower()
    if cat_type not in ("expense", "income", "credit", "investment", "self_transfer", "bill_payment", "refunded", "borrowed", "settlement"):
        cat_type = "expense" if direction == "debit" else ("income" if INCOME_SIGNAL_RE.search(text) else "credit")
    merchant = (
        _extract_group(str(patterns.get("merchant") or ""), text)
        or str(fixed.get("merchant") or "")
        or guess_institution(sender, text)
        or subject[:48].strip()
        or "Transaction"
    )
    acct_id = _extract_group(str(patterns.get("account_identifier") or ""), text) or str(
        fixed.get("account_identifier") or ""
    )
    ref_id = _extract_group(str(patterns.get("reference_id") or ""), text)
    institution = str(fixed.get("institution") or guess_institution(sender, text))
    # Never let a generic learned rule (e.g. "Axis Bank UPI Debit Alert" with fixed category_type="expense")
    # hide mutual-fund/SIP/broker investments as expenses.
    if cat_type == "expense" and direction == "debit" and INVESTMENT_SIGNAL_RE.search(f"{merchant} {subject} {clean_body}"):
        cat_type = "investment"
        category = "Investments"
    else:
        category = str(fixed.get("category") or guess_category(f"{merchant} {subject} {clean_body}", cat_type))
    return ParseResult(
        kind="transaction",
        transaction=ParsedTransaction(
            txn_date=txn_date,
            txn_time=parse_time(text),
            amount=amount,
            currency=str(fixed.get("currency") or detect_currency(text, default_currency)).upper(),
            direction=direction,
            category_type=cat_type,
            category=category[:40],
            merchant=merchant[:80],
            description=subject[:140].strip(),
            reference_id=ref_id[:48],
            account_identifier=acct_id[:24],
            institution=institution[:60],
            available_balance=extract_available_balance(text),
            parse_method="learned_regex",
            confidence=0.9,
        ),
        parse_method="learned_regex",
        extra={"matched_rule_id": rule.get("id"), "rule_name": rule.get("name")},
    )


def apply_learned_rules(
    rules: list[dict[str, Any]],
    sender: str,
    subject: str,
    body: str,
    fallback_date: str | None = None,
    default_currency: str = "INR",
) -> ParseResult | None:
    """Apply enabled learned regex rules in priority order; returns first match."""
    clean_body = strip_html(body)
    if is_noise_email(subject, clean_body):
        return None
    for rule in rules:
        if not rule.get("enabled", 1):
            continue
        res = apply_single_learned_rule(rule, sender, subject, clean_body, fallback_date, default_currency)
        if res is not None:
            return res
    return None


def parse_email_regex(
    sender: str,
    subject: str,
    body: str,
    fallback_date: str | None = None,
    default_currency: str = "INR",
    learned_rules: list[dict[str, Any]] | None = None,
) -> ParseResult:
    clean_body = strip_html(body)
    if is_noise_email(subject, clean_body):
        return ParseResult(kind="skip", reason="noise_or_otp")

    # 1. Try LLM-learned bank/biller regex rules first (cheapest & most specific)
    if learned_rules:
        learned = apply_learned_rules(
            learned_rules, sender, subject, clean_body, fallback_date=fallback_date, default_currency=default_currency
        )
        if learned is not None:
            return learned

    # 2. Fall back to built-in regex templates
    bill = parse_bill_regex(sender, subject, clean_body, default_currency=default_currency)
    if bill is not None:
        return ParseResult(kind="bill", bill=bill, parse_method="regex")

    txn = parse_transaction_regex(
        sender, subject, clean_body, fallback_date=fallback_date, default_currency=default_currency
    )
    if txn is not None:
        return ParseResult(kind="transaction", transaction=txn, parse_method="regex")

    if not has_finance_signal(subject, clean_body):
        return ParseResult(kind="skip", reason="no_finance_signal")

    return ParseResult(kind="unknown", reason="regex_miss")
