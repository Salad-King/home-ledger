from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from typing import Any

from .config import Settings
from .parser import (
    ParseResult,
    ParsedBill,
    ParsedTransaction,
    guess_category,
    parse_amount,
    parse_date,
    strip_html,
)

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """You extract structured financial data from bank, card, UPI, investment, and bill reminder emails.
Respond with ONLY a single JSON object (no markdown fences, no prose).

Choose ONE "kind":
- "transaction": a completed debit, credit, investment/SIP, self-transfer, or bill payment.
- "bill": a payment reminder, statement, or invoice asking for a future/current payment.
- "skip": OTPs, marketing promos, login alerts, or unrelated emails.

CRITICAL RULE FOR "bill":
- ALWAYS put the FULL / TOTAL amount due in "total_amount_due".
- NEVER put the minimum amount due in "total_amount_due". Put minimum due separately in "minimum_amount_due" (or null).
- If the email only mentions a minimum due and no total due, return {"kind": "skip", "reason": "missing_total_due"}.

JSON schema:
{
  "kind": "transaction" | "bill" | "skip",
  "reason": "short reason if skip",
  "transaction": {
    "txn_date": "YYYY-MM-DD",
    "amount": 1234.56,
    "currency": "INR",
    "direction": "debit" | "credit",
    "category_type": "expense" | "income" | "investment" | "self_transfer" | "bill_payment",
    "category": "Groceries | Dining | Utilities | Transport | Shopping | Healthcare | Rent & Home | Subscriptions | Investments | Salary | Transfer | Bill Payment | General",
    "merchant": "short clean merchant/biller name",
    "description": "short summary",
    "reference_id": "UTR/ref id or empty string",
    "account_identifier": "last 4 digits or empty string",
    "institution": "bank/broker name or empty string"
  },
  "bill": {
    "biller_name": "e.g. HDFC Credit Card 4321",
    "bill_type": "credit_card" | "utility" | "loan" | "subscription" | "other",
    "account_identifier": "last 4 digits or consumer id or empty string",
    "total_amount_due": 12345.67,
    "minimum_amount_due": 617.00,
    "currency": "INR",
    "due_date": "YYYY-MM-DD"
  }
}"""


def _extract_json_object(content: str) -> dict[str, Any] | None:
    text = content.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            try:
                data = json.loads(text[start : end + 1])
                return data if isinstance(data, dict) else None
            except json.JSONDecodeError:
                return None
    return None


def fetch_openrouter_models(settings: Settings, limit: int = 120) -> list[dict[str, Any]]:
    """Fetch live OpenRouter models sorted cheapest-first (no auth required)."""
    url = f"{settings.openrouter_base_url}/models"
    req = urllib.request.Request(url, method="GET", headers={"X-Title": settings.openrouter_app_name})
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    rows: list[dict[str, Any]] = []
    for m in data.get("data", []):
        mid = str(m.get("id") or "")
        if not mid or ":batch" in mid or "image" in mid:
            continue
        pricing = m.get("pricing") or {}
        try:
            in_pm = float(pricing.get("prompt", 0) or 0) * 1_000_000
            out_pm = float(pricing.get("completion", 0) or 0) * 1_000_000
        except (TypeError, ValueError):
            continue
        if in_pm < 0 or out_pm < 0:
            continue
        rows.append(
            {
                "id": mid,
                "name": str(m.get("name") or mid),
                "input_per_m": round(in_pm, 4),
                "output_per_m": round(out_pm, 4),
            }
        )
    rows.sort(key=lambda r: (r["input_per_m"] + r["output_per_m"], r["id"]))
    return rows[:limit]


def parse_email_with_openrouter(
    sender: str,
    subject: str,
    body: str,
    settings: Settings,
    fallback_date: str | None = None,
    model_override: str = "",
) -> ParseResult:
    """Call OpenRouter (cheap model) as worst-case fallback when regex cannot parse."""
    if not settings.openrouter_api_key:
        return ParseResult(kind="unknown", reason="openrouter_not_configured")

    model_to_use = (model_override or settings.openrouter_model).strip()
    clean_body = strip_html(body)[:5000]
    user_prompt = (
        f"Sender: {sender}\n"
        f"Subject: {subject}\n"
        f"Email date fallback: {fallback_date or ''}\n"
        f"Default currency: {settings.default_currency}\n\n"
        f"Body:\n{clean_body}"
    )

    payload = {
        "model": model_to_use,
        "temperature": 0,
        "max_tokens": 450,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
    }

    url = f"{settings.openrouter_base_url}/chat/completions"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {settings.openrouter_api_key}",
            "Content-Type": "application/json",
            "X-Title": settings.openrouter_app_name,
        },
    )

    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:300]
        logger.warning("OpenRouter HTTP %s (%s): %s", exc.code, model_to_use, err_body)
        return ParseResult(kind="unknown", reason=f"openrouter_http_{exc.code}", llm_model=model_to_use)
    except Exception as exc:
        logger.warning("OpenRouter request failed (%s): %s", model_to_use, exc)
        return ParseResult(kind="unknown", reason=f"openrouter_error:{exc}", llm_model=model_to_use)

    try:
        outer = json.loads(raw)
        content = outer["choices"][0]["message"]["content"]
        tokens = int(outer.get("usage", {}).get("total_tokens", 0) or 0)
        model_used = outer.get("model") or model_to_use
    except Exception as exc:
        return ParseResult(kind="unknown", reason=f"openrouter_bad_response:{exc}")

    data = _extract_json_object(content)
    if not data:
        return ParseResult(
            kind="unknown",
            reason="openrouter_invalid_json",
            llm_model=model_used,
            llm_tokens=tokens,
        )

    kind = str(data.get("kind", "skip")).strip().lower()
    if kind == "skip":
        return ParseResult(
            kind="skip",
            reason=str(data.get("reason") or "llm_skipped"),
            parse_method="llm",
            llm_model=model_used,
            llm_tokens=tokens,
        )

    if kind == "bill" and isinstance(data.get("bill"), dict):
        b = data["bill"]
        raw_total = b.get("total_amount_due")
        total = parse_amount(str(raw_total)) if raw_total is not None else None
        raw_min = b.get("minimum_amount_due")
        min_due = parse_amount(str(raw_min)) if raw_min not in (None, "", 0, "0") else None
        due_date = parse_date(str(b.get("due_date") or ""))
        if total and due_date:
            bill_type = str(b.get("bill_type") or "other").lower()
            if bill_type not in ("credit_card", "utility", "loan", "subscription", "other"):
                bill_type = "other"
            return ParseResult(
                kind="bill",
                bill=ParsedBill(
                    biller_name=str(b.get("biller_name") or subject[:40] or "Bill").strip()[:80],
                    bill_type=bill_type,
                    account_identifier=str(b.get("account_identifier") or "").strip()[:24],
                    total_amount_due=total,
                    minimum_amount_due=min_due,
                    currency=str(b.get("currency") or settings.default_currency).upper()[:6],
                    due_date=due_date,
                    statement_key=due_date[:7],
                    parse_method="llm",
                    confidence=0.8,
                ),
                parse_method="llm",
                llm_model=model_used,
                llm_tokens=tokens,
            )

    if kind == "transaction" and isinstance(data.get("transaction"), dict):
        t = data["transaction"]
        raw_amt = t.get("amount")
        amount = parse_amount(str(raw_amt)) if raw_amt is not None else None
        if amount:
            txn_date = parse_date(str(t.get("txn_date") or "")) or fallback_date
            if not txn_date:
                from datetime import datetime

                txn_date = datetime.now().date().isoformat()
            direction = str(t.get("direction") or "debit").lower()
            if direction not in ("debit", "credit"):
                direction = "debit"
            cat_type = str(t.get("category_type") or "expense").lower()
            if cat_type not in ("expense", "income", "investment", "self_transfer", "bill_payment"):
                cat_type = "expense" if direction == "debit" else "income"
            merchant = str(t.get("merchant") or subject[:48] or "Transaction").strip()[:80]
            category = str(t.get("category") or "").strip() or guess_category(merchant, cat_type)
            return ParseResult(
                kind="transaction",
                transaction=ParsedTransaction(
                    txn_date=txn_date,
                    amount=amount,
                    currency=str(t.get("currency") or settings.default_currency).upper()[:6],
                    direction=direction,
                    category_type=cat_type,
                    category=category[:40],
                    merchant=merchant,
                    description=str(t.get("description") or subject[:140]).strip()[:200],
                    reference_id=str(t.get("reference_id") or "").strip()[:48],
                    account_identifier=str(t.get("account_identifier") or "").strip()[:24],
                    institution=str(t.get("institution") or "").strip()[:60],
                    parse_method="llm",
                    confidence=0.8,
                ),
                parse_method="llm",
                llm_model=model_used,
                llm_tokens=tokens,
            )

    return ParseResult(
        kind="unknown",
        reason="llm_incomplete_payload",
        parse_method="llm",
        llm_model=model_used,
        llm_tokens=tokens,
    )
