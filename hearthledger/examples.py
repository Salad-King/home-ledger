from __future__ import annotations

import json
import re
from typing import Any

from .db import Database, utc_now

_EMAIL_ANGLE_RE = re.compile(r"<([^>]+@[^>]+)>")
_EMAIL_BARE_RE = re.compile(r"([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})")

VALID_DIRECTIONS = ("debit", "credit")
VALID_CATEGORY_TYPES = ("expense", "income", "credit", "investment", "self_transfer", "bill_payment", "refunded", "borrowed", "settlement")
VALID_BILL_TYPES = ("credit_card", "utility", "loan", "subscription", "other")


def extract_sender_email(sender: str) -> str:
    """Extract normalized lowercase email address from a MIME From header."""
    raw = (sender or "").strip()
    if not raw:
        return ""
    m = _EMAIL_ANGLE_RE.search(raw)
    if m:
        return m.group(1).strip().lower()
    m = _EMAIL_BARE_RE.search(raw)
    if m:
        return m.group(1).strip().lower()
    return raw.lower()[:160]


def extract_sender_domain(sender_email: str) -> str:
    addr = extract_sender_email(sender_email)
    if "@" in addr:
        return addr.split("@", 1)[1].strip()[:120]
    return ""


def _normalize_hhmm(raw_time: str) -> str:
    s = (raw_time or "").strip()
    if not s:
        return ""
    m = re.search(r"(\d{1,2}:\d{2})", s)
    return m.group(1).zfill(5) if m else ""


def validate_and_normalize_example_json(raw: Any) -> dict[str, Any]:
    """Validate and normalize an expected LLM output JSON object to match the app schema."""
    data = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(data, dict):
        raise ValueError("expected_json must be a JSON object")
    kind = str(data.get("kind") or "").strip().lower()
    if kind not in ("transaction", "bill", "skip"):
        raise ValueError("kind must be 'transaction', 'bill', or 'skip'")

    if kind == "skip":
        return {"kind": "skip", "reason": str(data.get("reason") or "skipped").strip()[:120]}

    if kind == "transaction":
        t = data.get("transaction")
        if not isinstance(t, dict):
            raise ValueError("transaction object is required when kind='transaction'")
        amt_raw = str(t.get("amount", "")).replace(",", "").strip()
        try:
            amount = round(float(amt_raw), 2)
        except ValueError:
            raise ValueError("transaction.amount must be a valid number")
        if amount <= 0:
            raise ValueError("transaction.amount must be positive")
        direction = str(t.get("direction") or "debit").strip().lower()
        if direction not in VALID_DIRECTIONS:
            # Handle common label mixup where caller puts category_type into direction
            if direction == "bill_payment":
                direction = "debit"
            else:
                raise ValueError("transaction.direction must be 'debit' or 'credit'")
        cat_type = str(t.get("category_type") or "expense").strip().lower()
        if cat_type not in VALID_CATEGORY_TYPES:
            if cat_type in ("debit", "spend"):
                cat_type = "expense"
            elif cat_type == "credit":
                cat_type = "income"
            else:
                raise ValueError(
                    f"transaction.category_type must be one of {', '.join(VALID_CATEGORY_TYPES)}"
                )
        txn_date = str(t.get("txn_date") or "").strip()[:10]
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", txn_date):
            raise ValueError("transaction.txn_date must be YYYY-MM-DD")
        raw_bal = t.get("available_balance")
        avail_bal: float | None = None
        if raw_bal not in (None, ""):
            try:
                avail_bal = round(float(str(raw_bal).replace(",", "").strip()), 2)
            except ValueError:
                avail_bal = None
        acct_id = str(t.get("account_identifier") or "").strip()
        # Prefer last 4 digits if masked like XX2222 / XXXXXXXX1111
        digits_m = re.search(r"(\d{4})\s*$", acct_id)
        if digits_m:
            acct_id = digits_m.group(1)
        raw_merch = str(t.get("merchant") or "").strip()
        if not raw_merch or raw_merch.lower() in ("unknown", "unkown", "n/a", "na"):
            raw_merch = "Merchant NA"
        out_txn: dict[str, Any] = {
            "txn_date": txn_date,
            "txn_time": _normalize_hhmm(str(t.get("txn_time") or "")),
            "amount": amount,
            "currency": str(t.get("currency") or "INR").strip().upper()[:6],
            "direction": direction,
            "category_type": cat_type,
            "category": str(t.get("category") or ("Bill Payment" if cat_type == "bill_payment" else "General")).strip()[:40],
            "merchant": raw_merch[:80],
            "description": str(t.get("description") or "").strip()[:200],
            "reference_id": str(t.get("reference_id") or "").strip()[:48],
            "account_identifier": acct_id[:24],
            "institution": str(t.get("institution") or "").strip()[:60],
        }
        if avail_bal is not None:
            out_txn["available_balance"] = avail_bal
        return {"kind": "transaction", "transaction": out_txn}

    b = data.get("bill")
    if not isinstance(b, dict):
        raise ValueError("bill object is required when kind='bill'")
    try:
        total_due = round(float(str(b.get("total_amount_due", "")).replace(",", "").strip()), 2)
    except ValueError:
        raise ValueError("bill.total_amount_due must be a valid number")
    if total_due <= 0:
        raise ValueError("bill.total_amount_due must be positive")
    due_date = str(b.get("due_date") or "").strip()[:10]
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", due_date):
        raise ValueError("bill.due_date must be YYYY-MM-DD")
    raw_min = b.get("minimum_amount_due")
    min_due: float | None = None
    if raw_min not in (None, "", 0, "0"):
        try:
            min_due = round(float(str(raw_min).replace(",", "").strip()), 2)
        except ValueError:
            min_due = None
    bill_type = str(b.get("bill_type") or "other").strip().lower()
    if bill_type not in VALID_BILL_TYPES:
        bill_type = "other"
    autopay_date = str(b.get("autopay_date") or "").strip()[:10]
    if autopay_date and not re.match(r"^\d{4}-\d{2}-\d{2}$", autopay_date):
        raise ValueError("bill.autopay_date must be YYYY-MM-DD when provided")
    out_bill: dict[str, Any] = {
        "biller_name": str(b.get("biller_name") or "Bill").strip()[:80],
        "bill_type": bill_type,
        "account_identifier": str(b.get("account_identifier") or "").strip()[:24],
        "total_amount_due": total_due,
        "minimum_amount_due": min_due,
        "currency": str(b.get("currency") or "INR").strip().upper()[:6],
        "due_date": due_date,
    }
    if autopay_date:
        out_bill["autopay_date"] = autopay_date
    return {"kind": "bill", "bill": out_bill}


DEFAULT_SEED_EXAMPLES: list[dict[str, Any]] = [
    {
        "sender_email": "dbsbank@dbs.com",
        "name": "DBS Funds Transfer Debit (with balance)",
        "subject_pattern": "funds transfer",
        "processing_context": (
            "Previous balance: INR 7676.00\n"
            "Email available balance: INR 7258.00\n"
            "Balance math check: 7676.00 - 418.00 = 7258.00 (EXACT DEBIT MATCH)"
        ),
        "sample_email": (
            "Subject: digibank alert – Funds transfer successful\n"
            "From: DBS Bank <dbsbank@dbs.com>\n\n"
            "Dear Customer,\n"
            "Thank you for choosing DBS Bank.\n"
            "Your funds transfer request for INR 418.00 from Account Number XXXXXXXX1111 "
            "has been completed on 31-Dec-2026 and the funds have been credited to the beneficiary account.\n"
            "The available balance in your account is INR 7258.00."
        ),
        "expected_json": {
            "kind": "transaction",
            "transaction": {
                "txn_date": "2026-12-31",
                "txn_time": "12:20",
                "amount": 418.0,
                "currency": "INR",
                "direction": "debit",
                "category_type": "expense",
                "category": "General",
                "merchant": "Merchant NA",
                "description": "digibank alert – Funds transfer successful",
                "reference_id": "",
                "account_identifier": "1111",
                "institution": "DBS Bank",
                "available_balance": 7258.0,
            },
        },
    },
    {
        "sender_email": "alerts@axis.bank.in",
        "name": "Axis Bank UPI Debit Alert",
        "subject_pattern": "",
        "processing_context": "Previous balance: INR 7676.00",
        "sample_email": (
            "29-12-2026\n"
            "Dear Customer,\n"
            "Here's the summary of your transaction:\n"
            "Amount Debited: INR 4691.68\n"
            "Account Number: XX2222\n"
            "Date & Time: 29-12-26, 10:33:14 IST\n"
            "Transaction Info: UPI/P2M/000000000101/ACME RETAIL LLP\n"
            "Regards, Axis Bank Ltd."
        ),
        "expected_json": {
            "kind": "transaction",
            "transaction": {
                "txn_date": "2026-12-29",
                "txn_time": "10:33",
                "amount": 4691.68,
                "currency": "INR",
                "direction": "debit",
                "category_type": "expense",
                "category": "General",
                "merchant": "ACME RETAIL LLP",
                "description": "UPI - Axis bank debit",
                "reference_id": "000000000101",
                "account_identifier": "2222",
                "institution": "Axis Bank",
            },
        },
    },
    {
        "sender_email": "alerts@axis.bank.in",
        "name": "Axis Bank Upcoming Autopay E-Mandate",
        "subject_pattern": "upcoming autopay",
        "processing_context": (
            "Upcoming e-mandate pre-debit notice (not yet charged). "
            "Treat Max Limit as the mandate cap, NOT minimum_amount_due."
        ),
        "sample_email": (
            "Subject: Upcoming autopay transaction on your Axis Bank Card\n"
            "From: Axis Bank Alerts <alerts@axis.bank.in>\n\n"
            "01-01-2027\n"
            "Dear Customer,\n\n"
            "Here's a summary of the upcoming autopay transaction as per the e-mandate "
            "setup by you on your Axis Bank Card:\n"
            "Transaction Amount:\nINR 199.00\n"
            "Merchant Name:\nExample Cloud\n"
            "To Be Debited By:\n03-01-2027\n"
            "Max Limit:\nINR 199.00\n"
            "Axis Bank Card No.\nXX4444\n"
            "Autopay ID:\nDEMO00AUTO\n"
            "Please keep sufficient limit/balance on the card/account to process the auto debit."
        ),
        "expected_json": {
            "kind": "bill",
            "bill": {
                "biller_name": "Example Cloud",
                "bill_type": "subscription",
                "account_identifier": "4444",
                "total_amount_due": 199.0,
                "minimum_amount_due": None,
                "currency": "INR",
                "due_date": "2027-01-03",
                "autopay_date": "2027-01-03",
            },
        },
    },
    {
        "sender_email": "onlinesbicard@sbicard.com",
        "name": "SBI Credit Card Spend Alert",
        "subject_pattern": "transaction alert",
        "processing_context": "Credit limit: 50000.00",
        "sample_email": (
            "Subject: Transaction Alert from SBI Card\n"
            "From: SBI Card Transaction Alert <onlinesbicard@sbicard.com>\n\n"
            "Dear Cardholder,\n"
            "This is to inform you that,\n"
            "Rs.3,394.41 spent on your SBI Credit Card ending 3333 at DEMOONLINEUS on 30/11/26."
        ),
        "expected_json": {
            "kind": "transaction",
            "transaction": {
                "txn_date": "2026-11-30",
                "txn_time": "18:10",
                "amount": 3394.41,
                "currency": "INR",
                "direction": "debit",
                "category_type": "expense",
                "category": "General",
                "merchant": "DEMOONLINEUS",
                "description": "Credit card spend - SBI",
                "reference_id": "",
                "account_identifier": "3333",
                "institution": "SBI",
            },
        },
    },
    {
        "sender_email": "paynet@billdesk.in",
        "name": "BillDesk PayNet Credit Card Payment",
        "subject_pattern": "",
        "processing_context": "Available limit: 50000.00",
        "sample_email": (
            "From: PayNet Service <paynet@billdesk.in>\n"
            "Wed, Oct 28, 3:52 PM\n\n"
            "Dear Cardholder,\n"
            "Thank you for making payment towards your SBI Credit Card.\n"
            "Credit Card Number: xxxx xxxx xxxx 3333\n"
            "Amount Paid: Rs. 39168.09\n"
            "Payment Date: 28 Oct 2026\n"
            "Transaction Identification Number: DEMO0REF000001\n"
            "Payment Status: Success"
        ),
        "expected_json": {
            "kind": "transaction",
            "transaction": {
                "txn_date": "2026-10-28",
                "txn_time": "15:52",
                "amount": 39168.09,
                "currency": "INR",
                "direction": "debit",
                "category_type": "bill_payment",
                "category": "Bill Payment",
                "merchant": "SBI Credit Card",
                "description": "Credit card bill pay - SBI",
                "reference_id": "DEMO0REF000001",
                "account_identifier": "3333",
                "institution": "SBI",
            },
        },
    },
]


def seed_default_examples(db: Database) -> int:
    """Idempotently seed the built-in sender-based one-shot examples."""
    now = utc_now()
    inserted = 0
    with db.write() as conn:
        for ex in DEFAULT_SEED_EXAMPLES:
            sender_email = extract_sender_email(ex["sender_email"])
            domain = extract_sender_domain(sender_email)
            expected = validate_and_normalize_example_json(ex["expected_json"])
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO llm_examples(
                    sender_email, sender_domain, name, subject_pattern,
                    processing_context, sample_email, expected_json,
                    enabled, source, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, 'seed', ?, ?)
                """,
                (
                    sender_email,
                    domain,
                    ex["name"],
                    (ex.get("subject_pattern") or "").strip().lower(),
                    (ex.get("processing_context") or "").strip(),
                    ex["sample_email"].strip(),
                    json.dumps(expected, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            if cur.rowcount > 0:
                inserted += 1
        # Migrate previously seeded DBS example & normalize legacy "Unknown" merchant label in seed examples
        conn.execute(
            "UPDATE llm_examples SET expected_json = REPLACE(expected_json, '\"merchant\": \"Unknown\"', '\"merchant\": \"Merchant NA\"'), "
            "updated_at = ? WHERE source = 'seed' AND expected_json LIKE '%\"merchant\": \"Unknown\"%'",
            (now,),
        )
    return inserted


def find_matching_examples(
    db: Database,
    sender: str,
    subject: str = "",
    limit: int = 3,
) -> list[dict[str, Any]]:
    """Find enabled few-shot examples matching the exact sender `from` address.

    Prioritizes examples whose `subject_pattern` matches the email subject.
    """
    sender_email = extract_sender_email(sender)
    if not sender_email:
        return []
    subj_low = (subject or "").lower()
    with db.read() as conn:
        rows = conn.execute(
            """
            SELECT * FROM llm_examples
            WHERE enabled = 1 AND sender_email = ?
            ORDER BY CASE WHEN subject_pattern != '' THEN 0 ELSE 1 END, id ASC
            """,
            (sender_email,),
        ).fetchall()

    matched: list[dict[str, Any]] = []
    generic: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        pat = (d.get("subject_pattern") or "").strip().lower()
        if pat:
            if pat in subj_low:
                matched.append(d)
        else:
            generic.append(d)

    out = matched + generic
    return out[: max(1, limit)]


def format_account_context(
    account: dict[str, Any] | None,
    email_amount: float | None = None,
    email_available_balance: float | None = None,
    prev_balance_override: float | None = None,
    prev_balance_label: str = "",
    use_account_balance: bool = True,
) -> str:
    """Build processing context with account balance/limit and exact arithmetic debit/credit check."""
    if not account:
        if email_available_balance is not None:
            return f"Email available balance: {float(email_available_balance):.2f}"
        return ""
    lines: list[str] = []
    name = (account.get("name") or "").strip()
    ident = (account.get("identifier") or "").strip()
    acct_type = (account.get("account_type") or "bank").strip()
    cur = (account.get("currency") or "INR").strip()
    if name:
        lines.append(f"Account: {name}" + (f" (ending {ident})" if ident else "") + f" [{acct_type}]")
    bal = prev_balance_override if prev_balance_override is not None else (account.get("current_balance") if use_account_balance else None)
    limit = account.get("credit_limit")
    if acct_type == "credit_card":
        if limit is not None:
            lines.append(f"Credit limit: {cur} {float(limit):.2f}")
        if account.get("current_balance") is not None:
            lines.append(f"Available limit / balance: {cur} {float(account['current_balance']):.2f}")
    else:
        if bal is not None:
            updated = (prev_balance_label or account.get("balance_updated_at") or "").strip()
            suffix = f" (as of {updated[:16].replace('T', ' ')})" if updated else ""
            lines.append(f"Previous balance: {cur} {float(bal):.2f}{suffix}")
        if email_available_balance is not None:
            lines.append(f"Email available balance: {cur} {float(email_available_balance):.2f}")
        if bal is not None and email_available_balance is not None and email_amount is not None and email_amount > 0:
            prev_f = float(bal)
            avail_f = float(email_available_balance)
            amt_f = float(email_amount)
            if abs((prev_f - amt_f) - avail_f) <= 1.0:
                lines.append(
                    f"Balance math check: {prev_f:.2f} - {amt_f:.2f} = {prev_f - amt_f:.2f} ≈ {avail_f:.2f} (EXACT DEBIT MATCH)"
                )
            elif abs((prev_f + amt_f) - avail_f) <= 1.0:
                lines.append(
                    f"Balance math check: {prev_f:.2f} + {amt_f:.2f} = {prev_f + amt_f:.2f} ≈ {avail_f:.2f} (EXACT CREDIT MATCH)"
                )
            else:
                lines.append(
                    f"Balance math check: does NOT match {prev_f:.2f} ± {amt_f:.2f} vs {avail_f:.2f} (possible missing intervening transaction — trust email wording)"
                )
    return "\n".join(lines)


def build_few_shot_messages(examples: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Convert matched DB examples into OpenAI-compatible user/assistant few-shot message pairs."""
    msgs: list[dict[str, str]] = []
    for ex in examples:
        ctx = (ex.get("processing_context") or "").strip()
        sample = (ex.get("sample_email") or "").strip()
        user_parts = ["Example email from same sender:"]
        if ctx:
            user_parts.append(f"Processing context:\n{ctx}")
        user_parts.append(f"Email:\n{sample}")
        msgs.append({"role": "user", "content": "\n\n".join(user_parts)})
        msgs.append({"role": "assistant", "content": ex["expected_json"]})
    return msgs


def list_examples(db: Database) -> list[dict[str, Any]]:
    with db.read() as conn:
        rows = conn.execute(
            "SELECT * FROM llm_examples ORDER BY sender_email ASC, id ASC"
        ).fetchall()
    return [dict(r) for r in rows]


def upsert_example(
    db: Database,
    sender_email: str,
    sample_email: str,
    expected_json: Any,
    name: str = "",
    subject_pattern: str = "",
    processing_context: str = "",
    enabled: bool = True,
    source: str = "manual",
    example_id: int | None = None,
) -> dict[str, Any]:
    clean_sender = extract_sender_email(sender_email)
    if not clean_sender or "@" not in clean_sender:
        raise ValueError("A valid sender email address (e.g. dbsbank@dbs.com) is required")
    clean_sample = (sample_email or "").strip()[:10000]
    if not clean_sample:
        raise ValueError("sample_email is required")
    normalized = validate_and_normalize_example_json(expected_json)
    expected_str = json.dumps(normalized, ensure_ascii=False)
    domain = extract_sender_domain(clean_sender)
    clean_pat = (subject_pattern or "").strip().lower()[:120]
    clean_name = (name or f"Example: {clean_sender}").strip()[:100]
    clean_ctx = (processing_context or "").strip()[:500]
    now = utc_now()

    with db.write() as conn:
        if example_id:
            conn.execute(
                """
                UPDATE llm_examples
                SET sender_email = ?, sender_domain = ?, name = ?, subject_pattern = ?,
                    processing_context = ?, sample_email = ?, expected_json = ?,
                    enabled = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    clean_sender,
                    domain,
                    clean_name,
                    clean_pat,
                    clean_ctx,
                    clean_sample,
                    expected_str,
                    1 if enabled else 0,
                    now,
                    int(example_id),
                ),
            )
            eid = int(example_id)
        else:
            existing = conn.execute(
                "SELECT id FROM llm_examples WHERE sender_email = ? AND subject_pattern = ?",
                (clean_sender, clean_pat),
            ).fetchone()
            if existing:
                eid = int(existing["id"])
                conn.execute(
                    """
                    UPDATE llm_examples
                    SET name = ?, processing_context = ?, sample_email = ?, expected_json = ?,
                        enabled = ?, source = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        clean_name,
                        clean_ctx,
                        clean_sample,
                        expected_str,
                        1 if enabled else 0,
                        source,
                        now,
                        eid,
                    ),
                )
            else:
                eid = int(
                    conn.execute(
                        """
                        INSERT INTO llm_examples(
                            sender_email, sender_domain, name, subject_pattern,
                            processing_context, sample_email, expected_json,
                            enabled, source, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            clean_sender,
                            domain,
                            clean_name,
                            clean_pat,
                            clean_ctx,
                            clean_sample,
                            expected_str,
                            1 if enabled else 0,
                            source,
                            now,
                            now,
                        ),
                    ).lastrowid
                )
        row = conn.execute("SELECT * FROM llm_examples WHERE id = ?", (eid,)).fetchone()
    return dict(row)


def delete_example(db: Database, example_id: int) -> bool:
    with db.write() as conn:
        cur = conn.execute("DELETE FROM llm_examples WHERE id = ?", (int(example_id),))
        return cur.rowcount > 0
