from __future__ import annotations

import csv
import io
import json
import logging
import re
import sqlite3
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from .analytics import income_date_window
from .billing import format_money
from .config import Settings
from .db import Database, local_today, utc_now
from .notifier import deliver_user_alert
from .parser import compute_txn_dedup_hash, parse_amount, parse_date

logger = logging.getLogger(__name__)
DEFAULT_TRENDS_START_MONTH = "2027-01"
BUDGET_ALERT_THRESHOLDS = (40, 60, 80, 95)

DEFAULT_FX_RATES_INR: dict[str, float] = {
    "INR": 1.0,
    "USD": 84.0,
    "SGD": 63.0,
    "EUR": 91.0,
    "GBP": 106.0,
    "AED": 22.9,
}

PRESET_TAGS = ("80C", "80D", "Work", "Reimbursable", "Warranty", "Tax")
VALID_RULE_TYPES = (
    "",
    "expense",
    "credit",
    "income",
    "investment",
    "self_transfer",
    "bill_payment",
    "refunded",
    "borrowed",
    "settlement",
)


# ---------------------------------------------------------------------------
# FX Rates
# ---------------------------------------------------------------------------

def get_fx_rates(db: Database, base_currency: str = "INR") -> dict[str, float]:
    base = (base_currency or "INR").upper()
    rates: dict[str, float] = {base: 1.0}
    if base == "INR":
        rates.update(DEFAULT_FX_RATES_INR)
    with db.read() as conn:
        for r in conn.execute("SELECT currency, rate_to_base FROM fx_rates").fetchall():
            cur = str(r["currency"] or "").upper().strip()
            val = float(r["rate_to_base"] or 0)
            if cur and val > 0:
                rates[cur] = val
    rates[base] = 1.0
    return rates


def upsert_fx_rate(db: Database, currency: str, rate_to_base: float) -> dict[str, Any]:
    cur = (currency or "").upper().strip()[:6]
    if not cur or not re.fullmatch(r"[A-Z]{2,6}", cur):
        raise ValueError("Currency must be a 2-6 letter code (e.g. SGD, USD)")
    rate = float(rate_to_base)
    if rate <= 0:
        raise ValueError("FX rate must be positive")
    now = utc_now()
    with db.write() as conn:
        conn.execute(
            "INSERT INTO fx_rates(currency, rate_to_base, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(currency) DO UPDATE SET rate_to_base = excluded.rate_to_base, updated_at = excluded.updated_at",
            (cur, round(rate, 6), now),
        )
    return {"currency": cur, "rate_to_base": round(rate, 6), "updated_at": now}


def convert_to_base(amount: float, currency: str | None, rates: dict[str, float], base_currency: str = "INR") -> float:
    cur = (currency or base_currency).upper().strip()
    if cur == (base_currency or "INR").upper():
        return float(amount)
    rate = rates.get(cur, 1.0)
    return float(amount) * rate


def _fx_get_json(url: str, timeout: int = 12) -> Any:
    req = urllib.request.Request(
        url,
        method="GET",
        headers={"Accept": "application/json", "User-Agent": "HomeLedger/1.0"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}


def refresh_fx_rates(db: Database, base_currency: str = "INR") -> dict[str, Any]:
    """Refresh FX rates from open.er-api.com (with Yahoo Finance fallback). Zero API keys required."""
    base = (base_currency or "INR").upper().strip()
    targets: set[str] = set(DEFAULT_FX_RATES_INR.keys()) if base == "INR" else {"USD", "EUR", "GBP", "SGD", "AED", "INR"}
    with db.read() as conn:
        for tbl in ("fx_rates", "accounts", "portfolio_holdings"):
            try:
                for r in conn.execute(f"SELECT DISTINCT currency FROM {tbl}").fetchall():
                    c = str(r["currency"] or "").upper().strip()
                    if c:
                        targets.add(c)
            except Exception:
                pass
    targets.discard(base)

    updated: dict[str, float] = {}
    source = ""
    try:
        payload = _fx_get_json(f"https://open.er-api.com/v6/latest/{urllib.parse.quote(base)}")
        rates_map = payload.get("rates") if isinstance(payload, dict) else None
        if isinstance(rates_map, dict):
            for cur in sorted(targets):
                raw_rate = rates_map.get(cur)
                if isinstance(raw_rate, (int, float)) and float(raw_rate) > 0:
                    # open.er-api gives 1 BASE = X CUR; invert to store 1 CUR = Y BASE
                    updated[cur] = round(1.0 / float(raw_rate), 6)
            if updated:
                source = "open.er-api.com"
    except Exception as exc:
        logger.info("fx_open_er_api_failed base=%s err=%s", base, exc)

    # Fallback: Yahoo Finance ({CUR}{BASE}=X) for any missing currency
    missing = [c for c in sorted(targets) if c not in updated]
    if missing:
        yf_hits = 0
        for cur in missing:
            sym = f"{cur}{base}=X"
            try:
                data = _fx_get_json(f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym, safe='=')}?interval=1d&range=1d")
                res = ((data or {}).get("chart") or {}).get("result") or []
                meta = res[0].get("meta") if res else {}
                p = meta.get("regularMarketPrice") or meta.get("previousClose")
                if isinstance(p, (int, float)) and float(p) > 0:
                    updated[cur] = round(float(p), 6)
                    yf_hits += 1
            except Exception:
                continue
        if yf_hits:
            source = f"{source}+yahoo" if source else "yahoo"

    for cur, rate_val in updated.items():
        try:
            upsert_fx_rate(db, cur, rate_val)
        except ValueError:
            pass

    if updated:
        logger.info("fx_rates_refreshed base=%s source=%s count=%d", base, source, len(updated))
    return {
        "ok": bool(updated),
        "base_currency": base,
        "source": source,
        "updated_count": len(updated),
        "updated": updated,
        "rates": get_fx_rates(db, base),
    }


# ---------------------------------------------------------------------------
# Merchant Auto-Rules
# ---------------------------------------------------------------------------

def list_merchant_rules(db: Database, user_id: int) -> list[dict[str, Any]]:
    with db.read() as conn:
        rows = conn.execute(
            """
            SELECT * FROM merchant_rules
            WHERE owner_user_id IS NULL OR owner_user_id = ?
            ORDER BY enabled DESC, hits DESC, id DESC
            """,
            (user_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def upsert_merchant_rule(
    db: Database,
    user_id: int,
    pattern: str,
    category: str = "",
    category_type: str = "",
    is_shared: bool | None = None,
    shared_scope: bool = False,
    apply_existing: bool = False,
    rule_id: int | None = None,
) -> dict[str, Any]:
    pat = (pattern or "").strip()[:100]
    if len(pat) < 2:
        raise ValueError("Merchant pattern must be at least 2 characters")
    cat = (category or "").strip()[:40]
    ctype = (category_type or "").strip().lower()
    if ctype not in VALID_RULE_TYPES:
        raise ValueError("Invalid category_type")
    if not cat and not ctype and is_shared is None:
        raise ValueError("Set at least one of category, category_type, or is_shared")
    shared_val = None if is_shared is None else (1 if is_shared else 0)
    owner_val = None if shared_scope else user_id
    now = utc_now()

    with db.write() as conn:
        if rule_id:
            existing = conn.execute(
                "SELECT * FROM merchant_rules WHERE id = ? AND (owner_user_id IS NULL OR owner_user_id = ?)",
                (int(rule_id), user_id),
            ).fetchone()
            if not existing:
                raise LookupError("Merchant rule not found")
            conn.execute(
                "UPDATE merchant_rules SET pattern = ?, category = ?, category_type = ?, is_shared = ?, updated_at = ? WHERE id = ?",
                (pat, cat, ctype, shared_val, now, int(rule_id)),
            )
            rid = int(rule_id)
        else:
            dup = conn.execute(
                "SELECT id FROM merchant_rules WHERE LOWER(pattern) = LOWER(?) AND COALESCE(owner_user_id, 0) = COALESCE(?, 0)",
                (pat, owner_val),
            ).fetchone()
            if dup:
                rid = int(dup["id"])
                conn.execute(
                    "UPDATE merchant_rules SET category = ?, category_type = ?, is_shared = ?, enabled = 1, updated_at = ? WHERE id = ?",
                    (cat, ctype, shared_val, now, rid),
                )
            else:
                rid = int(
                    conn.execute(
                        "INSERT INTO merchant_rules(pattern, category, category_type, is_shared, owner_user_id, hits, enabled, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, 0, 1, ?, ?)",
                        (pat, cat, ctype, shared_val, owner_val, now, now),
                    ).lastrowid
                )

    applied_count = 0
    if apply_existing:
        applied_count = apply_rule_to_existing_transactions(db, rid, user_id)

    with db.read() as conn:
        row = conn.execute("SELECT * FROM merchant_rules WHERE id = ?", (rid,)).fetchone()
    out = dict(row) if row else {"id": rid}
    out["applied_count"] = applied_count
    return out


def delete_merchant_rule(db: Database, user_id: int, rule_id: int) -> bool:
    with db.write() as conn:
        cur = conn.execute(
            "DELETE FROM merchant_rules WHERE id = ? AND (owner_user_id IS NULL OR owner_user_id = ?)",
            (int(rule_id), user_id),
        )
        return cur.rowcount > 0


def apply_rule_to_existing_transactions(db: Database, rule_id: int, user_id: int) -> int:
    with db.read() as conn:
        rule = conn.execute(
            "SELECT * FROM merchant_rules WHERE id = ? AND (owner_user_id IS NULL OR owner_user_id = ?)",
            (int(rule_id), user_id),
        ).fetchone()
        if not rule:
            return 0
        pat = f"%{str(rule['pattern']).lower()}%"
        rows = conn.execute(
            """
            SELECT t.id, a.owner_type AS acct_owner_type
            FROM transactions t
            JOIN accounts a ON a.id = t.account_id
            WHERE (a.owner_type = 'joint' OR t.owner_user_id = ?)
              AND (LOWER(t.merchant) LIKE ? OR LOWER(COALESCE(t.description, '')) LIKE ?)
            """,
            (user_id, pat, pat),
        ).fetchall()
    if not rows:
        return 0
    now = utc_now()
    sets = ["updated_at = ?"]
    params_base: list[Any] = [now]
    if rule["category"]:
        sets.append("category = ?")
        params_base.append(rule["category"])
    if rule["category_type"]:
        sets.append("category_type = ?")
        params_base.append(rule["category_type"])
    count = 0
    with db.write() as conn:
        for r in rows:
            row_sets = list(sets)
            row_params = list(params_base)
            if rule["is_shared"] is not None and r["acct_owner_type"] == "personal":
                row_sets.append("is_shared = ?")
                row_params.append(int(rule["is_shared"]))
                if int(rule["is_shared"]) == 1:
                    row_sets.append("shared_by_user_id = ?")
                    row_params.append(user_id)
            row_params.append(int(r["id"]))
            conn.execute(f"UPDATE transactions SET {', '.join(row_sets)} WHERE id = ?", row_params)
            count += 1
        conn.execute("UPDATE merchant_rules SET hits = hits + ?, updated_at = ? WHERE id = ?", (count, now, int(rule_id)))
    return count


def apply_merchant_rules_to_txn(db: Database, txn_id: int) -> int | None:
    with db.read() as conn:
        txn = conn.execute(
            """
            SELECT t.id, t.merchant, t.description, t.owner_user_id, t.category_type, a.owner_type AS acct_owner_type
            FROM transactions t JOIN accounts a ON a.id = t.account_id WHERE t.id = ?
            """,
            (int(txn_id),),
        ).fetchone()
        if not txn:
            return None
        hay = f"{txn['merchant'] or ''} {txn['description'] or ''}".lower()
        rules = conn.execute(
            """
            SELECT * FROM merchant_rules
            WHERE enabled = 1 AND (owner_user_id IS NULL OR owner_user_id = ?)
            ORDER BY CASE WHEN owner_user_id IS NOT NULL THEN 0 ELSE 1 END, LENGTH(pattern) DESC, id DESC
            """,
            (txn["owner_user_id"],),
        ).fetchall()
    matched = None
    for r in rules:
        if str(r["pattern"]).lower() in hay:
            matched = r
            break
    if not matched:
        return None
    now = utc_now()
    sets = ["updated_at = ?"]
    params: list[Any] = [now]
    if matched["category"]:
        sets.append("category = ?")
        params.append(matched["category"])
    if matched["category_type"]:
        sets.append("category_type = ?")
        params.append(matched["category_type"])
    if matched["is_shared"] is not None and txn["acct_owner_type"] == "personal":
        sets.append("is_shared = ?")
        params.append(int(matched["is_shared"]))
        if int(matched["is_shared"]) == 1 and txn["owner_user_id"]:
            sets.append("shared_by_user_id = ?")
            params.append(int(txn["owner_user_id"]))
    params.append(int(txn_id))
    with db.write() as conn:
        conn.execute(f"UPDATE transactions SET {', '.join(sets)} WHERE id = ?", params)
        conn.execute("UPDATE merchant_rules SET hits = hits + 1, updated_at = ? WHERE id = ?", (now, int(matched["id"])))
    return int(matched["id"])


# ---------------------------------------------------------------------------
# Tags Normalization
# ---------------------------------------------------------------------------

def normalize_tags(raw: Any) -> str:
    if raw is None:
        return ""
    if isinstance(raw, list):
        parts = [str(x).strip() for x in raw]
    else:
        parts = [p.strip() for p in str(raw).split(",")]
    seen: list[str] = []
    seen_low: set[str] = set()
    for p in parts:
        cleaned = re.sub(r"\s+", " ", p)[:24]
        if cleaned and cleaned.lower() not in seen_low:
            seen.append(cleaned)
            seen_low.add(cleaned.lower())
    return ", ".join(seen[:8])


# ---------------------------------------------------------------------------
# Anomalies: Balance Gaps & Possible Duplicates
# ---------------------------------------------------------------------------

def detect_anomalies_for_user(db: Database, user_id: int, month: str = "") -> dict[int, list[dict[str, Any]]]:
    """Return {txn_id: [{type, label, ...}]} for balance gaps and possible duplicates."""
    out: dict[int, list[dict[str, Any]]] = defaultdict(list)
    with db.read() as conn:
        where_vis = "(a.owner_type = 'joint' OR t.is_shared = 1 OR t.owner_user_id = ?)"
        params: list[Any] = [user_id]
        if month:
            where_vis += " AND t.txn_date LIKE ?"
            params.append(f"{month}%")
        rows = conn.execute(
            f"""
            SELECT t.id, t.account_id, t.txn_date, t.txn_time, t.txn_ts, t.amount, t.currency,
                   t.direction, t.category_type, t.reference_id, t.available_balance,
                   t.transfer_pair_id, a.account_type
            FROM transactions t
            JOIN accounts a ON a.id = t.account_id
            WHERE {where_vis}
            ORDER BY t.account_id ASC, t.txn_date ASC, COALESCE(NULLIF(t.txn_ts, ''), '') ASC,
                     COALESCE(NULLIF(t.txn_time, ''), '') ASC, t.id ASC
            """,
            params,
        ).fetchall()

    # 1. Duplicate charge detection (same account, date, rounded amount, direction, unpaired)
    by_dup_key: dict[tuple[Any, ...], list[int]] = defaultdict(list)
    for r in rows:
        if r["category_type"] in ("self_transfer", "settlement") and r["transfer_pair_id"]:
            continue
        k = (int(r["account_id"]), str(r["txn_date"]), round(float(r["amount"]), 2), str(r["direction"]))
        by_dup_key[k].append(int(r["id"]))
    for k, ids in by_dup_key.items():
        if len(ids) >= 2:
            for tid in ids:
                out[tid].append({
                    "type": "duplicate",
                    "label": "Possible dup",
                    "count": len(ids),
                })

    # 2. Balance gap detection on non-credit-card accounts with available_balance
    prev_by_acct: dict[int, Any] = {}
    for r in rows:
        if (r["account_type"] or "bank") == "credit_card":
            continue
        avail = r["available_balance"]
        if avail is None:
            continue
        aid = int(r["account_id"])
        prev = prev_by_acct.get(aid)
        if prev is not None:
            prev_bal = float(prev["available_balance"])
            amt = float(r["amount"])
            expected = prev_bal + amt if r["direction"] == "credit" else prev_bal - amt
            diff = round(float(avail) - expected, 2)
            if abs(diff) > 1.0:
                out[int(r["id"])].append({
                    "type": "balance_gap",
                    "label": f"Gap: {diff:+.2f}",
                    "diff": diff,
                    "expected": round(expected, 2),
                    "actual": round(float(avail), 2),
                })
        prev_by_acct[aid] = r

    return dict(out)


# ---------------------------------------------------------------------------
# CSV Export
# ---------------------------------------------------------------------------

def export_transactions_csv(
    db: Database,
    user_id: int,
    scope: str = "all",
    month: str = "",
    fy: str = "",
    account_id: str = "",
    category_type: str = "",
    tag: str = "",
    q: str = "",
) -> str:
    where = ["(a.owner_type = 'joint' OR t.is_shared = 1 OR t.owner_user_id = ?)"]
    params: list[Any] = [user_id]
    if scope == "home":
        where.append("(a.owner_type = 'joint' OR t.is_shared = 1)")
    elif scope == "personal":
        where.append("(a.owner_type = 'personal' AND a.owner_user_id = ?)")
        params.append(user_id)
    if fy and re.fullmatch(r"\d{4}", fy):
        y = int(fy)
        where.append("t.txn_date >= ? AND t.txn_date <= ?")
        params.extend([f"{y}-04-01", f"{y + 1}-03-31"])
    elif month:
        where.append("t.txn_date LIKE ?")
        params.append(f"{month}%")
    if account_id.isdigit():
        where.append("t.account_id = ?")
        params.append(int(account_id))
    if category_type:
        where.append("t.category_type = ?")
        params.append(category_type)
    if tag:
        where.append("LOWER(COALESCE(t.tags, '')) LIKE ?")
        params.append(f"%{tag.strip().lower()}%")
    if q:
        like = f"%{q.strip().lower()}%"
        where.append(
            "(LOWER(t.merchant) LIKE ? OR LOWER(t.description) LIKE ? OR LOWER(t.category) LIKE ? "
            "OR LOWER(COALESCE(t.notes, '')) LIKE ? OR LOWER(COALESCE(t.tags, '')) LIKE ?)"
        )
        params.extend([like, like, like, like, like])

    with db.read() as conn:
        rows = conn.execute(
            f"""
            SELECT t.txn_date, t.txn_time, a.name AS account_name, a.identifier AS account_id_last4,
                   t.direction, t.category_type, t.category, t.merchant, t.amount, t.currency,
                   t.is_shared, t.home_share_pct, t.home_share_amount, t.available_balance,
                   t.tags, t.reference_id, t.description, t.notes, t.source
            FROM transactions t
            JOIN accounts a ON a.id = t.account_id
            WHERE {' AND '.join(where)}
            ORDER BY t.txn_date DESC, COALESCE(NULLIF(t.txn_time, ''), '') DESC, t.id DESC
            """,
            params,
        ).fetchall()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "date", "time", "account", "last4", "direction", "signed_amount", "amount", "currency",
        "type", "category", "merchant", "shared_home", "home_share_amount", "available_balance",
        "tags", "reference_id", "description", "notes", "source",
    ])
    for r in rows:
        amt = float(r["amount"])
        signed = amt if r["direction"] == "credit" else -amt
        shared_amt = ""
        if r["is_shared"]:
            shared_amt = (
                f"{float(r['home_share_amount']):.2f}"
                if r["home_share_amount"] is not None
                else f"{amt * (float(r['home_share_pct']) / 100.0):.2f}"
            )
        writer.writerow([
            r["txn_date"], r["txn_time"] or "", r["account_name"], r["account_id_last4"] or "",
            r["direction"], f"{signed:.2f}", f"{amt:.2f}", r["currency"],
            r["category_type"], r["category"], r["merchant"],
            "yes" if r["is_shared"] else "no", shared_amt,
            "" if r["available_balance"] is None else f"{float(r['available_balance']):.2f}",
            r["tags"] or "", r["reference_id"] or "", r["description"] or "",
            r["notes"] or "", r["source"] or "",
        ])
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Budgets
# ---------------------------------------------------------------------------

DEFAULT_BUDGET_CATEGORIES: tuple[str, ...] = (
    "Groceries",
    "Dining",
    "Utilities",
    "Transport",
    "Shopping",
    "Healthcare",
    "Rent & Home",
    "Subscriptions",
    "General",
)


def _normalize_budget_categories(
    categories: list[str] | None,
    fallback_category: str = "",
) -> list[str]:
    raw_items: list[str] = []
    if categories is not None:
        for item in categories:
            s = str(item or "").strip()[:40]
            if s:
                raw_items.append(s)
    elif fallback_category:
        s = str(fallback_category or "").strip()[:40]
        if s:
            raw_items.append(s)
    seen: set[str] = set()
    out: list[str] = []
    for item in raw_items:
        key = item.lower()
        if key not in seen:
            seen.add(key)
            out.append(item)
        if len(out) >= 20:
            break
    return out


def _parse_budget_categories(raw_json: Any, fallback_category: str) -> list[str]:
    if raw_json:
        try:
            parsed = json.loads(str(raw_json))
            if isinstance(parsed, list):
                cleaned = _normalize_budget_categories([str(x) for x in parsed])
                if cleaned:
                    return cleaned
        except (TypeError, ValueError):
            pass
    return _normalize_budget_categories(None, fallback_category)


def _format_budget_label(cat_list: list[str], explicit_label: str = "") -> str:
    label = (explicit_label or "").strip()[:60]
    if label:
        return label
    if not cat_list:
        return ""
    if len(cat_list) == 1:
        return cat_list[0][:60]
    joined = " + ".join(cat_list)
    if len(joined) <= 60:
        return joined
    prefix = " + ".join(cat_list[:2])
    suffix = f" +{len(cat_list) - 2}"
    return (prefix[: max(1, 60 - len(suffix))] + suffix).strip()


def get_budgets_with_spend(db: Database, user_id: int, month: str, base_currency: str = "INR") -> dict[str, Any]:
    rates = get_fx_rates(db, base_currency)
    month_like = f"{month}%"
    with db.read() as conn:
        budget_rows = conn.execute(
            """
            SELECT * FROM budgets
            WHERE scope = 'home' OR (scope = 'personal' AND owner_user_id = ?)
            ORDER BY scope ASC, category ASC
            """,
            (user_id,),
        ).fetchall()
        visible_cat_rows = conn.execute(
            """
            SELECT DISTINCT TRIM(t.category) AS cat
            FROM transactions t JOIN accounts a ON a.id = t.account_id
            WHERE ((a.owner_type = 'joint' OR t.is_shared = 1)
                   OR (a.owner_type = 'personal' AND a.owner_user_id = ?))
              AND t.category_type = 'expense'
              AND t.direction = 'debit'
              AND TRIM(COALESCE(t.category, '')) <> ''
            """,
            (user_id,),
        ).fetchall()
        # Actual spends by category for home & personal (excluding pass-through stories)
        excl_story = (
            " AND NOT EXISTS (SELECT 1 FROM story_transactions st JOIN stories s ON s.id = st.story_id "
            "WHERE st.transaction_id = t.id AND s.exclude_from_totals = 1)"
        )
        home_txns = conn.execute(
            f"""
            SELECT t.id, t.txn_date, t.txn_time, t.merchant, t.category, t.amount, t.currency,
                   t.home_share_amount, t.home_share_pct, a.name AS account_name, a.identifier AS account_identifier
            FROM transactions t JOIN accounts a ON a.id = t.account_id
            WHERE (a.owner_type = 'joint' OR t.is_shared = 1)
              AND t.category_type = 'expense' AND t.direction = 'debit'
              AND t.txn_date LIKE ?{excl_story}
            ORDER BY t.txn_date DESC, COALESCE(NULLIF(t.txn_time, ''), '') DESC, t.id DESC
            """,
            (month_like,),
        ).fetchall()
        pers_txns = conn.execute(
            f"""
            SELECT t.id, t.txn_date, t.txn_time, t.merchant, t.category, t.amount, t.currency,
                   a.name AS account_name, a.identifier AS account_identifier
            FROM transactions t JOIN accounts a ON a.id = t.account_id
            WHERE a.owner_type = 'personal' AND a.owner_user_id = ?
              AND t.category_type = 'expense' AND t.direction = 'debit'
              AND t.txn_date LIKE ?{excl_story}
            ORDER BY t.txn_date DESC, COALESCE(NULLIF(t.txn_time, ''), '') DESC, t.id DESC
            """,
            (user_id, month_like),
        ).fetchall()

    home_spend: dict[str, float] = defaultdict(float)
    home_items: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in home_txns:
        raw_share = (
            float(r["home_share_amount"])
            if r["home_share_amount"] is not None
            else float(r["amount"]) * (float(r["home_share_pct"]) / 100.0)
        )
        counted = convert_to_base(raw_share, r["currency"], rates, base_currency)
        key = str(r["category"]).strip().lower()
        home_spend[key] += counted
        home_items[key].append({
            "id": int(r["id"]),
            "txn_date": r["txn_date"],
            "txn_time": r["txn_time"] or "",
            "merchant": r["merchant"],
            "category": r["category"],
            "account_name": r["account_name"],
            "account_identifier": r["account_identifier"] or "",
            "amount": round(float(r["amount"]), 2),
            "counted_amount": round(counted, 2),
            "currency": r["currency"],
        })

    pers_spend: dict[str, float] = defaultdict(float)
    pers_items: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in pers_txns:
        counted = convert_to_base(float(r["amount"]), r["currency"], rates, base_currency)
        key = str(r["category"]).strip().lower()
        pers_spend[key] += counted
        pers_items[key].append({
            "id": int(r["id"]),
            "txn_date": r["txn_date"],
            "txn_time": r["txn_time"] or "",
            "merchant": r["merchant"],
            "category": r["category"],
            "account_name": r["account_name"],
            "account_identifier": r["account_identifier"] or "",
            "amount": round(float(r["amount"]), 2),
            "counted_amount": round(counted, 2),
            "currency": r["currency"],
        })

    items = []
    budget_cat_names: list[str] = []
    for b in budget_rows:
        scope = str(b["scope"])
        raw_cats = b["categories"] if "categories" in b.keys() else ""
        b_cats = _parse_budget_categories(raw_cats, str(b["category"]))
        budget_cat_names.extend(b_cats)
        cat_keys = [c.lower() for c in b_cats]
        src_spend = home_spend if scope == "home" else pers_spend
        src_items = home_items if scope == "home" else pers_items
        spent = round(sum(src_spend.get(k, 0.0) for k in cat_keys), 2)
        seen_ids: set[int] = set()
        txns_for_b: list[dict[str, Any]] = []
        for k in cat_keys:
            for txn in src_items.get(k, []):
                tid = int(txn["id"])
                if tid not in seen_ids:
                    seen_ids.add(tid)
                    txns_for_b.append(txn)
        txns_for_b.sort(key=lambda x: (x["txn_date"], x["txn_time"], x["id"]), reverse=True)
        limit = convert_to_base(float(b["monthly_limit"]), b["currency"], rates, base_currency)
        pct = round((spent / limit) * 100.0, 1) if limit > 0 else 0.0
        status = "over" if spent > limit else ("warn" if pct >= 80.0 else "ok")
        items.append({
            "id": int(b["id"]),
            "scope": scope,
            "category": b["category"],
            "categories": b_cats,
            "monthly_limit": round(limit, 2),
            "currency": base_currency,
            "spent": spent,
            "remaining": round(limit - spent, 2),
            "pct": pct,
            "status": status,
            "txn_count": len(txns_for_b),
            "transactions": txns_for_b,
        })
    cat_map: dict[str, str] = {}
    for c in DEFAULT_BUDGET_CATEGORIES:
        cat_map.setdefault(c.lower(), c)
    for r in visible_cat_rows:
        c = str(r["cat"] or "").strip()
        if c:
            cat_map.setdefault(c.lower(), c)
    for c in budget_cat_names:
        c = c.strip()
        if c:
            cat_map.setdefault(c.lower(), c)
    available_categories = sorted(cat_map.values(), key=lambda s: s.lower())
    return {
        "month": month,
        "currency": base_currency,
        "budgets": items,
        "available_categories": available_categories,
    }


def upsert_budget(
    db: Database,
    user_id: int,
    scope: str,
    category: str,
    monthly_limit: float,
    currency: str = "INR",
    categories: list[str] | None = None,
    budget_id: int | None = None,
) -> dict[str, Any]:
    sc = "personal" if scope == "personal" else "home"
    cat_list = _normalize_budget_categories(categories, category)
    if not cat_list:
        raise ValueError("Select at least one category")
    cat = _format_budget_label(cat_list, explicit_label=category)
    if not cat:
        raise ValueError("Category is required")
    lim = round(float(monthly_limit), 2)
    if lim <= 0:
        raise ValueError("Monthly limit must be positive")
    cur_code = currency.upper()[:6]
    cats_json = json.dumps(cat_list)
    owner_uid = user_id if sc == "personal" else None
    now = utc_now()
    try:
        with db.write() as conn:
            if budget_id is not None:
                row = conn.execute(
                    "SELECT id FROM budgets WHERE id = ? AND (scope = 'home' OR owner_user_id = ?)",
                    (int(budget_id), user_id),
                ).fetchone()
                if not row:
                    raise LookupError("Budget not found")
                bid = int(row["id"])
                conn.execute(
                    "UPDATE budgets SET scope = ?, owner_user_id = ?, category = ?, categories = ?, "
                    "monthly_limit = ?, currency = ?, updated_at = ? WHERE id = ?",
                    (sc, owner_uid, cat, cats_json, lim, cur_code, now, bid),
                )
            else:
                existing = conn.execute(
                    "SELECT id FROM budgets WHERE scope = ? AND COALESCE(owner_user_id, 0) = COALESCE(?, 0) "
                    "AND LOWER(category) = LOWER(?)",
                    (sc, owner_uid, cat),
                ).fetchone()
                if existing:
                    bid = int(existing["id"])
                    conn.execute(
                        "UPDATE budgets SET category = ?, categories = ?, monthly_limit = ?, currency = ?, updated_at = ? "
                        "WHERE id = ?",
                        (cat, cats_json, lim, cur_code, now, bid),
                    )
                else:
                    bid = int(
                        conn.execute(
                            "INSERT INTO budgets(owner_user_id, scope, category, categories, monthly_limit, currency, created_at, updated_at) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                            (owner_uid, sc, cat, cats_json, lim, cur_code, now, now),
                        ).lastrowid
                    )
    except sqlite3.IntegrityError as exc:
        raise ValueError("A budget with that name already exists in this scope") from exc
    return {
        "id": bid,
        "scope": sc,
        "category": cat,
        "categories": cat_list,
        "monthly_limit": lim,
        "currency": cur_code,
    }


def delete_budget(db: Database, user_id: int, budget_id: int) -> bool:
    with db.write() as conn:
        cur = conn.execute(
            "DELETE FROM budgets WHERE id = ? AND (scope = 'home' OR owner_user_id = ?)",
            (int(budget_id), user_id),
        )
        return cur.rowcount > 0


def check_budget_alerts(
    db: Database,
    settings: Settings,
    month: str | None = None,
) -> list[dict[str, Any]]:
    """Auto-send alerts once per threshold (40%, 60%, 80%, 95%) per budget & month.

    - Home budgets notify all household users.
    - Personal budgets notify ONLY their owner (strict privacy invariant).
    - If spend jumps across multiple thresholds at once, only the highest
      newly-crossed threshold is delivered and lower crossed ones are marked
      so users never get a burst of duplicate alerts.
    """
    ym = month if (month and re.fullmatch(r"\d{4}-\d{2}", month)) else local_today()[:7]
    base_cur = settings.default_currency
    with db.read() as conn:
        all_users = [dict(r) for r in conn.execute("SELECT * FROM users ORDER BY id ASC").fetchall()]
    if not all_users:
        return []

    sent: list[dict[str, Any]] = []
    now = utc_now()
    today_str = local_today()

    for target_user in all_users:
        uid = int(target_user["id"])
        data = get_budgets_with_spend(db, uid, ym, base_cur)
        for b in data.get("budgets", []):
            # Personal budgets notify only their owner; home budgets notify all users
            pct = float(b.get("pct") or 0.0)
            crossed = [th for th in BUDGET_ALERT_THRESHOLDS if pct >= th]
            if not crossed:
                continue
            bid = int(b["id"])
            with db.read() as conn:
                already = {
                    int(r["threshold"])
                    for r in conn.execute(
                        "SELECT threshold FROM budget_alerts_sent WHERE budget_id = ? AND user_id = ? AND month = ?",
                        (bid, uid, ym),
                    ).fetchall()
                }
            new_thresholds = [th for th in crossed if th not in already]
            if not new_thresholds:
                continue
            top_th = max(new_thresholds)
            scope_lbl = "Home" if b["scope"] == "home" else "Personal"
            title = f"Budget {top_th}%: {b['category']} ({scope_lbl})"
            msg = (
                f"{scope_lbl} {b['category']} budget for {ym} reached {pct:.1f}% "
                f"({format_money(b['spent'], base_cur)} of {format_money(b['monthly_limit'], base_cur)})."
            )
            if b["remaining"] < 0:
                msg += f" Over budget by {format_money(abs(b['remaining']), base_cur)}."
            else:
                msg += f" Remaining: {format_money(b['remaining'], base_cur)}."
            priority = "high" if top_th >= 80 else "default"
            delivery = deliver_user_alert(target_user, title, msg, settings, priority=priority)
            with db.write() as conn:
                for th in new_thresholds:
                    conn.execute(
                        "INSERT OR IGNORE INTO budget_alerts_sent(budget_id, user_id, month, threshold, sent_at) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (bid, uid, ym, th, now),
                    )
                conn.execute(
                    "INSERT INTO alerts(user_id, bill_id, alert_date, alert_type, title, message, delivery_status, created_at) "
                    "VALUES (?, NULL, ?, ?, ?, ?, ?, ?)",
                    (uid, today_str, f"budget_{top_th}", title, msg, delivery, now),
                )
            sent.append({
                "user_id": uid,
                "budget_id": bid,
                "category": b["category"],
                "scope": b["scope"],
                "month": ym,
                "threshold": top_th,
                "pct": pct,
                "delivery": delivery,
            })
    return sent


# ---------------------------------------------------------------------------
# Recurring Expenses & Subscriptions
# ---------------------------------------------------------------------------

def detect_recurring(db: Database, user_id: int, base_currency: str = "INR", lookback_months: int = 6) -> dict[str, Any]:
    rates = get_fx_rates(db, base_currency)
    cutoff = (date.today().replace(day=1) - timedelta(days=31 * max(2, lookback_months))).isoformat()
    with db.read() as conn:
        rows = conn.execute(
            """
            SELECT t.id, t.txn_date, t.amount, t.currency, t.category_type, t.category,
                   t.merchant, t.description, a.owner_type AS acct_owner_type, t.is_shared
            FROM transactions t JOIN accounts a ON a.id = t.account_id
            WHERE (a.owner_type = 'joint' OR t.owner_user_id = ?)
              AND t.direction = 'debit'
              AND t.category_type IN ('expense', 'investment', 'bill_payment')
              AND t.txn_date >= ?
              AND LOWER(TRIM(t.merchant)) NOT IN ('', 'merchant na', 'unknown', 'manual entry')
            ORDER BY t.txn_date ASC
            """,
            (user_id, cutoff),
        ).fetchall()

    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        key = re.sub(r"[^a-z0-9]+", " ", str(r["merchant"]).lower()).strip()
        if not key or len(key) < 2:
            continue
        amt_base = convert_to_base(float(r["amount"]), r["currency"], rates, base_currency)
        grouped[key].append({
            "date": r["txn_date"],
            "month": r["txn_date"][:7],
            "amount": round(amt_base, 2),
            "merchant": r["merchant"],
            "category": r["category"],
            "category_type": r["category_type"],
            "is_autopay": "autopay" in str(r["description"] or "").lower() or r["category"] == "Subscriptions",
            "is_shared": bool(r["is_shared"] or r["acct_owner_type"] == "joint"),
        })

    items = []
    for key, evs in grouped.items():
        months = sorted({e["month"] for e in evs})
        if len(months) < 2:
            continue
        amts = [e["amount"] for e in evs]
        avg_amt = sum(amts) / len(amts)
        if avg_amt <= 0:
            continue
        # Require consistent amount (within 15% of average) or explicit autopay/subscription
        spread = (max(amts) - min(amts)) / avg_amt
        is_sub = any(e["is_autopay"] for e in evs)
        if spread > 0.15 and not is_sub:
            continue
        last = evs[-1]
        prev = evs[-2]
        price_change_pct = round(((last["amount"] - prev["amount"]) / prev["amount"]) * 100.0, 1) if prev["amount"] > 0 else 0.0
        kind = "sip" if last["category_type"] == "investment" else ("subscription" if is_sub else "recurring")
        items.append({
            "merchant": last["merchant"],
            "category": last["category"],
            "kind": kind,
            "months_seen": len(months),
            "avg_amount": round(avg_amt, 2),
            "last_amount": last["amount"],
            "last_date": last["date"],
            "annual_est": round(avg_amt * 12.0, 2),
            "price_change_pct": price_change_pct,
            "price_hiked": price_change_pct > 3.0,
            "is_shared": last["is_shared"],
        })

    items.sort(key=lambda x: (-x["months_seen"], -x["avg_amount"]))
    total_monthly = round(sum(i["avg_amount"] for i in items if i["kind"] != "sip"), 2)
    total_sip = round(sum(i["avg_amount"] for i in items if i["kind"] == "sip"), 2)
    return {
        "currency": base_currency,
        "monthly_recurring_spend": total_monthly,
        "monthly_recurring_sip": total_sip,
        "annual_recurring_spend": round(total_monthly * 12.0, 2),
        "items": items,
    }


# ---------------------------------------------------------------------------
# Trends & Account Net Worth Snapshots
# ---------------------------------------------------------------------------

def _shift_month(ym: str, delta: int) -> str:
    y, m = int(ym[:4]), int(ym[5:7])
    total = y * 12 + (m - 1) + delta
    return f"{total // 12:04d}-{(total % 12) + 1:02d}"


def capture_account_snapshots(db: Database, month: str) -> int:
    now = utc_now()
    count = 0
    with db.write() as conn:
        accts = conn.execute(
            "SELECT id, current_balance, currency FROM accounts WHERE is_active = 1 AND current_balance IS NOT NULL"
        ).fetchall()
        for a in accts:
            existing = conn.execute(
                "SELECT source FROM account_snapshots WHERE account_id = ? AND month = ?",
                (a["id"], month),
            ).fetchone()
            if existing and existing["source"] == "manual":
                continue
            conn.execute(
                "INSERT INTO account_snapshots(account_id, month, balance, currency, source, updated_at) "
                "VALUES (?, ?, ?, ?, 'auto', ?) "
                "ON CONFLICT(account_id, month) DO UPDATE SET balance = excluded.balance, "
                "currency = excluded.currency, updated_at = excluded.updated_at",
                (a["id"], month, round(float(a["current_balance"]), 2), a["currency"], now),
            )
            count += 1
    return count


def upsert_account_snapshot(db: Database, user_id: int, account_id: int, month: str, balance: float) -> dict[str, Any]:
    if not re.fullmatch(r"\d{4}-\d{2}", month or ""):
        raise ValueError("month must be YYYY-MM")
    with db.read() as conn:
        acct = conn.execute(
            "SELECT * FROM accounts WHERE id = ? AND is_active = 1", (int(account_id),)
        ).fetchone()
    if not acct or (acct["owner_type"] == "personal" and acct["owner_user_id"] != user_id):
        raise LookupError("Account not found")
    bal = round(float(balance), 2)
    now = utc_now()
    with db.write() as conn:
        conn.execute(
            "INSERT INTO account_snapshots(account_id, month, balance, currency, source, updated_at) "
            "VALUES (?, ?, ?, ?, 'manual', ?) "
            "ON CONFLICT(account_id, month) DO UPDATE SET balance = excluded.balance, "
            "currency = excluded.currency, source = 'manual', updated_at = excluded.updated_at",
            (int(account_id), month, bal, acct["currency"], now),
        )
    return {"account_id": int(account_id), "month": month, "balance": bal, "currency": acct["currency"], "source": "manual"}


def get_trends(
    db: Database,
    user_id: int,
    end_month: str,
    months: int = 6,
    base_currency: str = "INR",
    scope: str = "all",
) -> dict[str, Any]:
    scope_clean = scope if scope in ("all", "home", "personal") else "all"
    n = max(3, min(24, int(months or 6)))
    ym = end_month if re.fullmatch(r"\d{4}-\d{2}", end_month or "") else date.today().isoformat()[:7]
    start_month = db.get_setting("trends_start_month", DEFAULT_TRENDS_START_MONTH).strip() or DEFAULT_TRENDS_START_MONTH
    capture_account_snapshots(db, ym)
    month_list = [m for m in (_shift_month(ym, i) for i in range(-(n - 1), 1)) if m >= start_month]
    if not month_list:
        return {"currency": base_currency, "scope": scope_clean, "start_month": start_month, "end_month": ym, "months": n, "series": []}
    rates = get_fx_rates(db, base_currency)
    excl_story = (
        " AND NOT EXISTS (SELECT 1 FROM story_transactions st JOIN stories s ON s.id = st.story_id "
        "WHERE st.transaction_id = t.id AND s.exclude_from_totals = 1)"
    )

    series = []
    with db.read() as conn:
        snaps = conn.execute(
            """
            SELECT s.month, s.balance, s.currency, a.account_type
            FROM account_snapshots s JOIN accounts a ON a.id = s.account_id
            WHERE a.is_active = 1 AND (a.owner_type = 'joint' OR a.owner_user_id = ?)
            """,
            (user_id,),
        ).fetchall()
        nw_by_month: dict[str, float] = defaultdict(float)
        for s in snaps:
            val = convert_to_base(float(s["balance"]), s["currency"], rates, base_currency)
            # Credit card balances are liabilities when positive
            if s["account_type"] == "credit_card" and val > 0:
                val = -val
            nw_by_month[str(s["month"])] += val

        for m in month_list:
            m_inc_start, m_inc_end = income_date_window(m)
            rows = conn.execute(
                f"""
                SELECT t.amount, t.currency, t.direction, t.category_type, t.is_shared,
                       t.home_share_pct, t.home_share_amount, a.owner_type AS acct_owner_type,
                       t.owner_user_id
                FROM transactions t JOIN accounts a ON a.id = t.account_id
                WHERE (a.owner_type = 'joint' OR t.is_shared = 1 OR t.owner_user_id = ?)
                  AND t.txn_date LIKE ?{excl_story}
                """,
                (user_id, f"{m}%"),
            ).fetchall()
            inc_rows = conn.execute(
                f"""
                SELECT t.amount, t.currency, a.owner_type AS acct_owner_type, t.owner_user_id
                FROM transactions t JOIN accounts a ON a.id = t.account_id
                WHERE (a.owner_type = 'joint' OR t.owner_user_id = ?)
                  AND t.category_type = 'income' AND t.direction = 'credit'
                  AND t.txn_date >= ? AND t.txn_date <= ?{excl_story}
                """,
                (user_id, m_inc_start, m_inc_end),
            ).fetchall()

            home_spend = 0.0
            home_refunds = 0.0
            home_income = 0.0
            home_investments = 0.0
            pers_only_spend = 0.0
            pers_refunds = 0.0
            pers_income = 0.0
            pers_investments = 0.0
            other_credits = 0.0

            for ir in inc_rows:
                amt = convert_to_base(float(ir["amount"]), ir["currency"], rates, base_currency)
                if ir["acct_owner_type"] == "joint":
                    home_income += amt
                elif ir["owner_user_id"] == user_id:
                    pers_income += amt

            for r in rows:
                amt = convert_to_base(float(r["amount"]), r["currency"], rates, base_currency)
                ct = r["category_type"]
                dr = r["direction"]
                is_joint = r["acct_owner_type"] == "joint"
                is_mine = r["owner_user_id"] == user_id
                is_shared = bool(r["is_shared"])
                if is_joint or is_shared:
                    share = (
                        convert_to_base(float(r["home_share_amount"]), r["currency"], rates, base_currency)
                        if r["home_share_amount"] is not None
                        else amt * (float(r["home_share_pct"]) / 100.0)
                    )
                    share = max(0.0, min(amt, share)) if is_shared and not is_joint else amt
                else:
                    share = 0.0
                priv_part = max(0.0, amt - share) if (is_mine and not is_joint) else 0.0

                if ct == "expense" and dr == "debit":
                    if is_joint or is_shared:
                        home_spend += share
                    if is_mine and not is_joint:
                        pers_only_spend += priv_part
                elif ct == "refunded" and dr == "credit":
                    if is_joint or is_shared:
                        home_refunds += share
                    if is_mine and not is_joint:
                        pers_refunds += priv_part
                elif ct == "credit" and dr == "credit" and (is_joint or is_mine):
                    other_credits += amt
                elif ct == "investment" and dr == "debit":
                    if is_joint:
                        home_investments += amt
                    elif is_mine:
                        pers_investments += amt

            home_net_spend = max(0.0, home_spend - home_refunds)
            pers_net_spend = max(0.0, pers_only_spend - pers_refunds)
            all_gross_spend = home_spend + pers_only_spend
            all_refunds = home_refunds + pers_refunds
            all_net_spend = max(0.0, all_gross_spend - all_refunds)
            all_income = home_income + pers_income
            all_investments = home_investments + pers_investments

            if scope_clean == "home":
                sel_income, sel_spend, sel_refunds, sel_net_spend, sel_inv = (
                    home_income, home_spend, home_refunds, home_net_spend, home_investments
                )
            elif scope_clean == "personal":
                sel_income, sel_spend, sel_refunds, sel_net_spend, sel_inv = (
                    pers_income, pers_only_spend, pers_refunds, pers_net_spend, pers_investments
                )
            else:
                sel_income, sel_spend, sel_refunds, sel_net_spend, sel_inv = (
                    all_income, all_gross_spend, all_refunds, all_net_spend, all_investments
                )

            savings = sel_income - sel_net_spend - sel_inv
            savings_rate = round((savings / sel_income) * 100.0, 1) if sel_income > 0 else 0.0
            series.append({
                "month": m,
                "home_spend": round(home_spend, 2),
                "home_refunds": round(home_refunds, 2),
                "home_net_spend": round(home_net_spend, 2),
                "home_income": round(home_income, 2),
                "home_investments": round(home_investments, 2),
                "personal_spend": round(pers_only_spend, 2),
                "personal_refunds": round(pers_refunds, 2),
                "personal_net_spend": round(pers_net_spend, 2),
                "personal_income": round(pers_income, 2),
                "personal_investments": round(pers_investments, 2),
                "gross_spend": round(sel_spend, 2),
                "refunds": round(sel_refunds, 2),
                "net_spend": round(sel_net_spend, 2),
                "income": round(sel_income, 2),
                "other_credits": round(other_credits, 2),
                "investments": round(sel_inv, 2),
                "savings": round(savings, 2),
                "savings_rate_pct": savings_rate,
                "net_worth": round(nw_by_month[m], 2) if m in nw_by_month else None,
            })

    return {"currency": base_currency, "scope": scope_clean, "start_month": start_month, "end_month": ym, "months": n, "series": series}


# ---------------------------------------------------------------------------
# Financial Year (Apr-Mar) & Tag Summary
# ---------------------------------------------------------------------------

def get_fy_summary(db: Database, user_id: int, fy_start_year: int, base_currency: str = "INR") -> dict[str, Any]:
    rates = get_fx_rates(db, base_currency)
    start = f"{fy_start_year}-04-01"
    end = f"{fy_start_year + 1}-03-31"
    inc_start, _ = income_date_window(f"{fy_start_year}-04")
    _, inc_end = income_date_window(f"{fy_start_year + 1}-03")
    with db.read() as conn:
        rows = conn.execute(
            """
            SELECT t.amount, t.currency, t.direction, t.category_type, t.category, t.tags
            FROM transactions t JOIN accounts a ON a.id = t.account_id
            WHERE (a.owner_type = 'joint' OR t.owner_user_id = ?)
              AND t.txn_date >= ? AND t.txn_date <= ?
            """,
            (user_id, start, end),
        ).fetchall()
        inc_rows = conn.execute(
            """
            SELECT t.amount, t.currency
            FROM transactions t JOIN accounts a ON a.id = t.account_id
            WHERE (a.owner_type = 'joint' OR t.owner_user_id = ?)
              AND t.category_type = 'income' AND t.direction = 'credit'
              AND t.txn_date >= ? AND t.txn_date <= ?
            """,
            (user_id, inc_start, inc_end),
        ).fetchall()
    by_tag: dict[str, float] = defaultdict(float)
    income = sum(convert_to_base(float(ir["amount"]), ir["currency"], rates, base_currency) for ir in inc_rows)
    expenses = 0.0
    refunds = 0.0
    investments = 0.0
    for r in rows:
        amt = convert_to_base(float(r["amount"]), r["currency"], rates, base_currency)
        ct, dr = r["category_type"], r["direction"]
        if ct == "expense" and dr == "debit":
            expenses += amt
        elif ct == "refunded" and dr == "credit":
            refunds += amt
        elif ct == "investment" and dr == "debit":
            investments += amt
        for tg in [p.strip() for p in str(r["tags"] or "").split(",") if p.strip()]:
            by_tag[tg] += amt if dr == "debit" else -amt
    return {
        "fy": f"{fy_start_year}-{str(fy_start_year + 1)[-2:]}",
        "start_date": start,
        "end_date": end,
        "currency": base_currency,
        "income": round(income, 2),
        "expenses": round(expenses, 2),
        "refunds": round(refunds, 2),
        "net_spend": round(max(0.0, expenses - refunds), 2),
        "investments": round(investments, 2),
        "by_tag": [{"tag": k, "total": round(v, 2)} for k, v in sorted(by_tag.items(), key=lambda x: -abs(x[1]))],
    }


# ---------------------------------------------------------------------------
# Bank Statement CSV Import & Reconciliation
# ---------------------------------------------------------------------------

def _pick_col(headers: list[str], *candidates: str) -> str | None:
    low_map = {h.strip().lower(): h for h in headers}
    for c in candidates:
        if c in low_map:
            return low_map[c]
    for h_low, h_orig in low_map.items():
        if any(c in h_low for c in candidates):
            return h_orig
    return None


def parse_statement_csv(csv_text: str) -> list[dict[str, Any]]:
    text = (csv_text or "").lstrip("\ufeff").strip()
    if not text:
        return []
    reader = csv.DictReader(io.StringIO(text))
    headers = list(reader.fieldnames or [])
    if not headers:
        return []

    c_date = _pick_col(headers, "txn date", "transaction date", "value date", "date")
    c_desc = _pick_col(headers, "narration", "particulars", "description", "merchant", "remarks", "details")
    c_debit = _pick_col(headers, "withdrawal", "debit", "dr amount", "dr")
    c_credit = _pick_col(headers, "deposit", "credit", "cr amount", "cr")
    c_amt = _pick_col(headers, "amount", "txn amount")
    c_dir = _pick_col(headers, "type", "dr/cr", "direction")
    c_ref = _pick_col(headers, "ref", "utr", "cheque", "reference")
    c_bal = _pick_col(headers, "closing balance", "available balance", "balance")
    if not c_date or (not c_debit and not c_credit and not c_amt):
        raise ValueError("CSV must contain Date and Amount (or Debit/Credit) columns")

    out: list[dict[str, Any]] = []
    for row in reader:
        tdate = parse_date(str(row.get(c_date) or "").strip())
        if not tdate:
            continue
        desc = re.sub(r"\s+", " ", str(row.get(c_desc) or "").strip()) if c_desc else ""
        ref = str(row.get(c_ref) or "").strip()[:48] if c_ref else ""
        bal = parse_amount(str(row.get(c_bal) or "")) if c_bal else None

        direction = ""
        amount = None
        if c_debit or c_credit:
            deb = parse_amount(str(row.get(c_debit) or "")) if c_debit else None
            cred = parse_amount(str(row.get(c_credit) or "")) if c_credit else None
            if deb and deb > 0:
                amount = deb
                direction = "debit"
            elif cred and cred > 0:
                amount = cred
                direction = "credit"
        if amount is None and c_amt:
            raw_a = str(row.get(c_amt) or "").strip()
            neg = raw_a.startswith("-") or raw_a.startswith("(")
            parsed = parse_amount(raw_a.lstrip("-(").rstrip(")"))
            if parsed and parsed > 0:
                amount = parsed
                dir_hint = str(row.get(c_dir) or "").strip().lower() if c_dir else ""
                if "cr" in dir_hint or "credit" in dir_hint:
                    direction = "credit"
                elif "dr" in dir_hint or "debit" in dir_hint or neg:
                    direction = "debit"
                else:
                    direction = "debit"
        if not amount or amount <= 0:
            continue
        out.append({
            "txn_date": tdate,
            "amount": round(float(amount), 2),
            "direction": direction or "debit",
            "merchant": (desc or "CSV Import")[:80],
            "description": desc[:200],
            "reference_id": ref,
            "available_balance": bal,
        })
    return out


def preview_statement_import(db: Database, user_id: int, account_id: int, csv_text: str) -> dict[str, Any]:
    with db.read() as conn:
        acct = conn.execute("SELECT * FROM accounts WHERE id = ? AND is_active = 1", (int(account_id),)).fetchone()
        if not acct or (acct["owner_type"] == "personal" and acct["owner_user_id"] != user_id):
            raise LookupError("Account not found")
        existing = conn.execute(
            "SELECT id, txn_date, amount, direction, merchant, reference_id FROM transactions WHERE account_id = ?",
            (int(account_id),),
        ).fetchall()

    parsed = parse_statement_csv(csv_text)
    items = []
    matched_count = 0
    for r in parsed:
        rd = date.fromisoformat(r["txn_date"])
        match_id = None
        for ex in existing:
            if ex["direction"] != r["direction"]:
                continue
            if abs(float(ex["amount"]) - r["amount"]) > 0.01:
                continue
            try:
                ed = date.fromisoformat(str(ex["txn_date"])[:10])
            except ValueError:
                continue
            if abs((ed - rd).days) <= 2:
                match_id = int(ex["id"])
                break
        if match_id:
            matched_count += 1
        items.append({**r, "matched_txn_id": match_id, "status": "matched" if match_id else "missing"})

    return {
        "account_id": int(account_id),
        "account_name": acct["name"],
        "total_rows": len(items),
        "matched_count": matched_count,
        "missing_count": len(items) - matched_count,
        "rows": items,
    }


def commit_statement_import(db: Database, user_id: int, account_id: int, rows: list[dict[str, Any]]) -> dict[str, Any]:
    with db.read() as conn:
        acct = conn.execute("SELECT * FROM accounts WHERE id = ? AND is_active = 1", (int(account_id),)).fetchone()
    if not acct or (acct["owner_type"] == "personal" and acct["owner_user_id"] != user_id):
        raise LookupError("Account not found")
    now = utc_now()
    inserted = 0
    skipped = 0
    is_shared = 1 if acct["owner_type"] == "joint" else 0
    inserted_meta: list[dict[str, Any]] = []
    for idx, r in enumerate(rows):
        try:
            tdate = parse_date(str(r.get("txn_date") or ""))
            amt = round(float(r.get("amount")), 2)
        except (TypeError, ValueError):
            skipped += 1
            continue
        if not tdate or amt <= 0:
            skipped += 1
            continue
        direction = "credit" if str(r.get("direction") or "").lower() == "credit" else "debit"
        cat_type = "expense" if direction == "debit" else "credit"
        cat = "General" if direction == "debit" else "Credit"
        merchant = str(r.get("merchant") or "CSV Import").strip()[:80]
        desc = str(r.get("description") or merchant).strip()[:200]
        ref = str(r.get("reference_id") or "").strip()[:48]
        avail = r.get("available_balance")
        avail_f = round(float(avail), 2) if avail not in (None, "") else None
        dhash = compute_txn_dedup_hash(int(account_id), tdate, amt, direction, merchant, ref or f"csv-{tdate}-{amt}")
        with db.write() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                "category_type, category, merchant, description, reference_id, dedup_hash, is_shared, "
                "available_balance, source, parse_method, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'csv_import', 'csv_import', ?, ?)",
                (
                    int(account_id), acct["owner_user_id"], tdate, amt, acct["currency"], direction,
                    cat_type, cat, merchant, desc, ref, dhash, is_shared, avail_f, now, now,
                ),
            )
            if cur.rowcount > 0:
                tid = int(cur.lastrowid)
                inserted += 1
                inserted_meta.append({
                    "id": tid,
                    "idx": idx,
                    "txn_date": tdate,
                    "amount": amt,
                    "direction": direction,
                    "category_type": cat_type,
                    "available_balance": avail_f,
                })
            else:
                tid = None
                skipped += 1
        if tid:
            apply_merchant_rules_to_txn(db, tid)

    if inserted_meta and acct["current_balance"] is not None:
        from .imap_sync import (
            _advance_balance_updated_at,
            _compute_balance_delta,
            _date_or_ts_to_utc_iso,
        )
        from .timeline import parse_iso_timestamp

        ordered = sorted(inserted_meta, key=lambda m: (m["txn_date"], m["idx"]))
        latest_snap_pos = -1
        for pos, m in enumerate(ordered):
            if m["available_balance"] is not None:
                latest_snap_pos = pos
        acct_ts = (acct["balance_updated_at"] or "").strip()
        acct_ep = parse_iso_timestamp(acct_ts)[1] if acct_ts else None
        cur_bal = float(acct["current_balance"])
        bal_changed = False
        new_ts = acct_ts
        with db.write() as conn:
            if latest_snap_pos >= 0:
                snap = ordered[latest_snap_pos]
                snap_iso = _date_or_ts_to_utc_iso(snap["txn_date"])
                snap_ep = parse_iso_timestamp(snap_iso)[1] if snap_iso else None
                if acct_ep is None or (snap_ep is not None and snap_ep >= acct_ep):
                    cur_bal = round(float(snap["available_balance"]), 2)
                    new_ts = _advance_balance_updated_at(new_ts, snap_iso) or ""
                    acct_ep = parse_iso_timestamp(new_ts)[1] if new_ts else acct_ep
                    bal_changed = True
            for m in ordered[latest_snap_pos + 1:]:
                m_iso = _date_or_ts_to_utc_iso(m["txn_date"])
                m_ep = parse_iso_timestamp(m_iso)[1] if m_iso else None
                if acct_ep is not None and (m_ep is None or m_ep < acct_ep):
                    continue
                delta = _compute_balance_delta(acct["account_type"] or "bank", m["direction"], m["category_type"], m["amount"])
                if abs(delta) > 0.001:
                    cur_bal = round(cur_bal + delta, 2)
                    new_ts = _advance_balance_updated_at(new_ts, m_iso) or ""
                    acct_ep = parse_iso_timestamp(new_ts)[1] if new_ts else acct_ep
                    bal_changed = True
                    conn.execute("UPDATE transactions SET balance_delta = ? WHERE id = ?", (delta, m["id"]))
            if bal_changed:
                conn.execute(
                    "UPDATE accounts SET current_balance = ?, balance_updated_at = ? WHERE id = ?",
                    (cur_bal, new_ts or None, int(account_id)),
                )

    return {"ok": True, "inserted": inserted, "skipped": skipped}
