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
    extract_available_balance,
    guess_category,
    parse_amount,
    parse_date,
    parse_time,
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

CRITICAL RULE FOR TRANSFERS & DIRECTION:
- If money is moving between the user's own accounts, to/from a joint account, or between family/household members, ALWAYS set "category_type": "self_transfer" and "category": "Transfer" (NEVER "expense" or "income").
- If an email says "funds transfer request ... from Account ... credited to the beneficiary account", money LEFT your account -> "direction": "debit", "category_type": "expense" (NOT "credit" and NOT "self_transfer" unless explicitly to your own account).
- If Processing context provides a Previous balance AND the email contains an available balance:
  * available_balance < previous_balance => MUST be "direction": "debit".
  * available_balance > previous_balance => MUST be "direction": "credit".
- Always extract "available_balance" as a number if present in the email, otherwise null.
- If the merchant/beneficiary name is not stated in the email, use "Merchant NA" (NEVER "Unknown").
- For credit card bill payments: "direction": "debit", "category_type": "bill_payment", "category": "Bill Payment".

JSON schema:
{
  "kind": "transaction" | "bill" | "skip",
  "reason": "short reason if skip",
  "transaction": {
    "txn_date": "YYYY-MM-DD",
    "txn_time": "HH:MM or empty string",
    "amount": 1234.56,
    "currency": "INR",
    "direction": "debit" | "credit",
    "category_type": "expense" | "income" | "investment" | "self_transfer" | "bill_payment",
    "category": "Groceries | Dining | Utilities | Transport | Shopping | Healthcare | Rent & Home | Subscriptions | Investments | Salary | Transfer | Bill Payment | General",
    "merchant": "short clean merchant/biller name",
    "description": "short summary",
    "reference_id": "UTR/ref id or empty string",
    "account_identifier": "last 4 digits or empty string",
    "institution": "bank/broker name or empty string",
    "available_balance": 7258.00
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


def _extract_json_object(content: str | None) -> dict[str, Any] | None:
    if not content or not isinstance(content, str):
        return None
    text = content.strip()
    if not text:
        return None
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


def _parse_avail_balance_field(raw: Any, body_text: str) -> float | None:
    if raw not in (None, ""):
        try:
            val = round(float(str(raw).replace(",", "").strip()), 2)
            if val >= 0:
                return val
        except ValueError:
            pass
    return extract_available_balance(body_text)


def parse_email_with_openrouter(
    sender: str,
    subject: str,
    body: str,
    settings: Settings,
    fallback_date: str | None = None,
    model_override: str = "",
    few_shot_examples: list[dict[str, Any]] | None = None,
    account_context: str = "",
) -> ParseResult:
    """Call OpenRouter/local LLM as fallback (with optional sender few-shot examples & balance context)."""
    if not settings.openrouter_api_key:
        return ParseResult(kind="unknown", reason="openrouter_not_configured")

    model_to_use = (model_override or settings.openrouter_model).strip()
    clean_body = strip_html(body)[:5000]
    ctx_block = f"Processing context:\n{account_context.strip()}\n\n" if (account_context or "").strip() else ""
    user_prompt = (
        f"{ctx_block}"
        f"Sender: {sender}\n"
        f"Subject: {subject}\n"
        f"Email date fallback: {fallback_date or ''}\n"
        f"Default currency: {settings.default_currency}\n\n"
        f"Body:\n{clean_body}"
    )

    messages: list[dict[str, str]] = [{"role": "system", "content": SYSTEM_PROMPT}]
    if few_shot_examples:
        from .examples import build_few_shot_messages

        messages.extend(build_few_shot_messages(few_shot_examples))
    messages.append({"role": "user", "content": user_prompt})

    payload = {
        "model": model_to_use,
        "temperature": 0,
        "max_tokens": 900,
        "response_format": {"type": "json_object"},
        "messages": messages,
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
        with urllib.request.urlopen(req, timeout=60) as resp:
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
        msg_obj = outer["choices"][0]["message"]
        content = msg_obj.get("content")
        if not content:
            content = msg_obj.get("reasoning") or ""
        tokens = int(outer.get("usage", {}).get("total_tokens", 0) or 0)
        model_used = outer.get("model") or model_to_use
    except Exception as exc:
        return ParseResult(kind="unknown", reason=f"openrouter_bad_response:{exc}")

    data = _extract_json_object(content)
    if not data:
        return ParseResult(
            kind="unknown",
            reason="openrouter_empty_or_invalid_json",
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
            merchant = str(t.get("merchant") or subject[:48] or "Merchant NA").strip()[:80]
            if merchant.lower() in ("unknown", "unkown", "n/a", "na"):
                merchant = "Merchant NA"
            category = str(t.get("category") or "").strip() or guess_category(merchant, cat_type)
            raw_time = str(t.get("txn_time") or "").strip()
            txn_time = ""
            if raw_time:
                import re as _re

                tm = _re.search(r"(\d{1,2}:\d{2})", raw_time)
                txn_time = tm.group(1).zfill(5) if tm else ""
            if not txn_time:
                txn_time = parse_time(f"{subject}\n{clean_body}")
            return ParseResult(
                kind="transaction",
                transaction=ParsedTransaction(
                    txn_date=txn_date,
                    txn_time=txn_time,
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
                    available_balance=_parse_avail_balance_field(t.get("available_balance"), clean_body),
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


SYNTH_REGEX_PROMPT = """You write compact, reusable Python regex rules to parse future emails from the same sender/template WITHOUT needing an LLM.
Respond with ONLY a single JSON object (no markdown fences).

Rules:
- Use Python re syntax (compiled with re.IGNORECASE | re.DOTALL).
- Every field pattern in "patterns" MUST have capture group 1 (...) extracting ONLY the value (e.g. amount digits like "([0-9][0-9,]*(?:\\.[0-9]{1,2})?)", date string, last 4 digits, merchant name).
- Keep patterns generic enough to match FUTURE emails with different amounts, dates, merchants, and ref IDs (do NOT hardcode specific numbers or dates).
- Avoid nested quantifiers (no (.+)* or (a+)+).
- For "bill": ALWAYS capture TOTAL amount due in "total_amount_due" — NEVER minimum due!

CRITICAL RULE FOR TRANSFERS:
- If money is moving between the user's own accounts, to/from a joint account, or between family/household members, ALWAYS set "category_type": "self_transfer" and "category": "Transfer" (NEVER "expense" or "income").
- If an email says "funds transfer request ... from Account ... credited to the beneficiary account", money LEFT your account -> "direction": "debit", "category_type": "expense" (NOT "credit", NOT "self_transfer" unless explicitly between own accounts).
- Follow any reference few-shot example(s) and Processing context (Previous balance vs available balance) provided.

JSON schema:
{
  "name": "Short descriptive rule name, e.g. HDFC UPI Debit",
  "kind": "transaction" | "bill",
  "sender_pattern": "optional regex matching sender email/domain, e.g. hdfcbank",
  "match_pattern": "regex identifying this specific template in subject+body",
  "patterns": {
    // for transaction:
    "amount": "regex with group 1 for amount",
    "merchant": "optional regex with group 1",
    "txn_date": "optional regex with group 1",
    "account_identifier": "optional regex with group 1 for last 4 digits",
    "reference_id": "optional regex with group 1"
    // for bill:
    "total_amount_due": "regex with group 1 for TOTAL due",
    "minimum_amount_due": "optional regex with group 1",
    "due_date": "regex with group 1 for due date",
    "biller_name": "optional regex with group 1",
    "account_identifier": "optional regex with group 1"
  },
  "fixed_fields": {
    "currency": "INR",
    "direction": "debit" | "credit",
    "category_type": "expense" | "income" | "investment" | "self_transfer" | "bill_payment",
    "bill_type": "credit_card" | "utility" | "loan" | "subscription" | "other",
    "institution": "optional bank/biller name",
    "biller_name": "optional biller name if static"
  }
}"""


JUDGE_PROMPT = """You are a strict financial email parser auditor (LLM-as-a-Judge).
Compare the extracted JSON produced by regex against the raw email below.
Respond with ONLY a single JSON object (no markdown fences).

Check:
1. Is "kind" right (transaction vs bill vs skip)?
2. For transactions: is amount, direction (debit/credit), category_type (expense/income/investment/self_transfer/bill_payment), account_identifier (last 4 digits), and merchant accurate?
3. For bills: is total_amount_due the FULL/TOTAL due (NOT minimum due!) and is due_date accurate?
4. If the email is noise/OTP/marketing promo and regex wrongly parsed it, verdict MUST be "fail" with corrected kind "skip".
5. If money is moving between own accounts, joint account, or family/household members, category_type MUST be "self_transfer" (NOT expense or income).

CRITICAL RULE FOR TRANSFERS:
- If money is moving between the user's own accounts, to/from a joint account, or between family/household members, ALWAYS set "category_type": "self_transfer" and "category": "Transfer" (NEVER "expense" or "income").
- If an email says "funds transfer request ... from Account ... credited to the beneficiary account", money LEFT your account -> "direction": "debit", "category_type": "expense" (NOT "credit", NOT "self_transfer" unless explicitly between own accounts).
- Follow any reference few-shot example(s) and Processing context (Previous balance vs available balance) provided.

JSON schema:
{
  "verdict": "pass" | "fail",
  "reason": "brief 1-sentence reason",
  "suggested_regex_update": "If verdict is fail, explain which regex field needs updating and provide a corrected Python regex pattern (group 1 = value). Null if pass.",
  "corrected": null | {
    "kind": "transaction" | "bill" | "skip",
    "reason": "if skip",
    "transaction": { ...same schema as extractor... },
    "bill": { ...same schema as extractor... }
  }
}"""


def _openrouter_chat_json(
    settings: Settings,
    system_prompt: str,
    user_prompt: str,
    model_override: str = "",
    max_tokens: int = 900,
    extra_messages: list[dict[str, str]] | None = None,
) -> tuple[dict[str, Any] | None, str, int, str]:
    """Low-level OpenRouter JSON chat call. Returns (parsed_dict, model_used, tokens, error_reason)."""
    if not settings.openrouter_api_key:
        return None, "", 0, "openrouter_not_configured"
    model_to_use = (model_override or settings.openrouter_model).strip()
    messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
    if extra_messages:
        messages.extend(extra_messages)
    messages.append({"role": "user", "content": user_prompt})
    payload = {
        "model": model_to_use,
        "temperature": 0,
        "max_tokens": max_tokens,
        "response_format": {"type": "json_object"},
        "messages": messages,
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
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:300]
        logger.warning("OpenRouter HTTP %s (%s): %s", exc.code, model_to_use, err_body)
        return None, model_to_use, 0, f"openrouter_http_{exc.code}"
    except Exception as exc:
        logger.warning("OpenRouter request failed (%s): %s", model_to_use, exc)
        return None, model_to_use, 0, f"openrouter_error:{exc}"
    try:
        outer = json.loads(raw)
        msg_obj = outer["choices"][0]["message"]
        content = msg_obj.get("content")
        if not content:
            content = msg_obj.get("reasoning") or ""
        tokens = int(outer.get("usage", {}).get("total_tokens", 0) or 0)
        model_used = outer.get("model") or model_to_use
    except Exception as exc:
        return None, model_to_use, 0, f"openrouter_bad_response:{exc}"
    data = _extract_json_object(content)
    if not data:
        return None, model_used, tokens, "openrouter_empty_or_invalid_json"
    return data, model_used, tokens, ""


def _parse_result_from_llm_dict(
    data: dict[str, Any],
    subject: str,
    settings: Settings,
    fallback_date: str | None,
    model_used: str,
    tokens: int,
    body_text: str = "",
) -> ParseResult:
    clean_body = strip_html(body_text) if body_text else ""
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
            merchant = str(t.get("merchant") or subject[:48] or "Merchant NA").strip()[:80]
            if merchant.lower() in ("unknown", "unkown", "n/a", "na"):
                merchant = "Merchant NA"
            category = str(t.get("category") or "").strip() or guess_category(merchant, cat_type)
            raw_time = str(t.get("txn_time") or "").strip()
            txn_time = ""
            if raw_time:
                import re as _re

                tm = _re.search(r"(\d{1,2}:\d{2})", raw_time)
                txn_time = tm.group(1).zfill(5) if tm else ""
            if not txn_time:
                txn_time = parse_time(f"{subject}\n{clean_body}")
            return ParseResult(
                kind="transaction",
                transaction=ParsedTransaction(
                    txn_date=txn_date,
                    txn_time=txn_time,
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
                    available_balance=_parse_avail_balance_field(t.get("available_balance"), clean_body),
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


def synthesize_regex_rule_with_openrouter(
    sender: str,
    subject: str,
    body: str,
    target_result: ParseResult,
    settings: Settings,
    model_override: str = "",
) -> tuple[dict[str, Any] | None, str, int]:
    """Ask OpenRouter to synthesize a reusable Python regex rule for this email format."""
    if target_result.kind not in ("transaction", "bill"):
        return None, "", 0
    expected: dict[str, Any] = {"kind": target_result.kind}
    if target_result.transaction:
        expected["transaction"] = target_result.transaction.__dict__
    elif target_result.bill:
        expected["bill"] = target_result.bill.__dict__
    clean_body = strip_html(body)[:3500]
    user_prompt = (
        f"Sender: {sender}\n"
        f"Subject: {subject}\n"
        f"Body:\n{clean_body}\n\n"
        f"Expected parsed output:\n{json.dumps(expected, indent=2)}"
    )
    data, model_used, tokens, err = _openrouter_chat_json(
        settings, SYNTH_REGEX_PROMPT, user_prompt, model_override=model_override, max_tokens=550
    )
    if err or not data:
        return None, model_used, tokens
    return data, model_used, tokens


def judge_parse_with_openrouter(
    sender: str,
    subject: str,
    body: str,
    regex_result: ParseResult,
    settings: Settings,
    fallback_date: str | None = None,
    model_override: str = "",
    few_shot_examples: list[dict[str, Any]] | None = None,
    account_context: str = "",
) -> dict[str, Any]:
    """Use OpenRouter LLM-as-a-Judge to verify a regex-parsed email."""
    extracted: dict[str, Any] = {"kind": regex_result.kind, "parse_method": regex_result.parse_method}
    if regex_result.transaction:
        extracted["transaction"] = regex_result.transaction.__dict__
    elif regex_result.bill:
        extracted["bill"] = regex_result.bill.__dict__
    clean_body = strip_html(body)[:3500]
    ctx_block = f"Processing context:\n{account_context.strip()}\n\n" if (account_context or "").strip() else ""
    ref_block = ""
    if few_shot_examples:
        ex_lines = []
        for ex in few_shot_examples:
            ex_lines.append(
                f"Sender: {ex.get('sender_email')}\n"
                f"Sample:\n{(ex.get('sample_email') or '')[:800]}\n"
                f"Expected JSON: {ex.get('expected_json')}"
            )
        ref_block = "Reference few-shot example(s) from this exact sender:\n" + "\n---\n".join(ex_lines) + "\n\n"
    user_prompt = (
        f"{ctx_block}{ref_block}"
        f"Sender: {sender}\n"
        f"Subject: {subject}\n"
        f"Email date fallback: {fallback_date or ''}\n"
        f"Body:\n{clean_body}\n\n"
        f"Regex extraction to audit:\n{json.dumps(extracted, indent=2)}"
    )
    data, model_used, tokens, err = _openrouter_chat_json(
        settings, JUDGE_PROMPT, user_prompt, model_override=model_override, max_tokens=1000
    )
    if err or not data:
        return {
            "verdict": "skipped",
            "reason": err or "judge_no_response",
            "suggested_regex_update": "",
            "corrected": None,
            "llm_model": model_used,
            "llm_tokens": tokens,
        }
    verdict = str(data.get("verdict") or "pass").strip().lower()
    if verdict not in ("pass", "fail"):
        verdict = "pass"
    corrected_res = None
    if verdict == "fail" and isinstance(data.get("corrected"), dict):
        cand = _parse_result_from_llm_dict(
            data["corrected"], subject, settings, fallback_date, model_used, tokens, body_text=clean_body
        )
        if cand.kind in ("transaction", "bill", "skip"):
            corrected_res = cand
    return {
        "verdict": verdict,
        "reason": str(data.get("reason") or "")[:240],
        "suggested_regex_update": str(data.get("suggested_regex_update") or "")[:360],
        "corrected": corrected_res,
        "llm_model": model_used,
        "llm_tokens": tokens,
    }
