from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .bookkeeping import convert_to_base, get_fx_rates, upsert_account_snapshot
from .config import Settings
from .db import Database, local_today, utc_now
from .llm import NUEXTRACT_SYSTEM_PROMPT, _extract_json_object, is_nuextract_model

logger = logging.getLogger(__name__)

MF_PORTFOLIO_TEMPLATE: dict[str, Any] = {
    "total_invested": "number",
    "total_current_value": "number",
    "holdings": [
        {
            "name": "verbatim-string",
            "invested_amount": "number",
            "current_value": "number",
            "units": "number",
            "avg_nav": "number",
            "current_nav": "number",
        }
    ],
}

INDSTOCKS_BASE = "https://api.indstocks.com"
INDMONEY_GLOBAL_BASE = "https://api.indmoney.com/global"


def _clean_token(raw: str) -> str:
    tok = (raw or "").strip()
    if tok.lower().startswith("bearer "):
        tok = tok[7:].strip()
    return tok


def _http_get_json(url: str, token: str, timeout: int = 20) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        method="GET",
        headers={
            "Authorization": token,
            "Accept": "application/json",
            "User-Agent": "HomeLedger/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:200]
        if exc.code in (401, 403):
            raise RuntimeError(f"HTTP {exc.code}: Access token rejected or expired (regenerate at indstocks.com)") from exc
        raise RuntimeError(f"HTTP {exc.code}: {body or exc.reason}") from exc
    except Exception as exc:
        raise RuntimeError(str(exc)) from exc


def _extract_ltp_value(val: Any) -> float | None:
    if isinstance(val, (int, float)):
        return float(val) if float(val) > 0 else None
    if isinstance(val, str):
        try:
            f = float(val.replace(",", "").strip())
            return f if f > 0 else None
        except ValueError:
            return None
    if isinstance(val, dict):
        for k in ("last_price", "ltp", "live_price", "price", "close", "lastTradedPrice"):
            v = _extract_ltp_value(val.get(k))
            if v is not None:
                return v
    return None


def _fetch_in_ltp_map(security_ids: list[str], token: str) -> dict[str, float]:
    out: dict[str, float] = {}
    uniq = [s for s in dict.fromkeys(security_ids) if s]
    for i in range(0, len(uniq), 50):
        batch = uniq[i : i + 50]
        codes = ",".join(f"NSE_{sid}" for sid in batch)
        url = f"{INDSTOCKS_BASE}/market/quotes/ltp?scrip-codes={urllib.parse.quote(codes, safe=',_')}"
        try:
            payload = _http_get_json(url, token, timeout=15)
        except Exception as exc:
            logger.info("indstocks_ltp_fetch_skipped err=%s", exc)
            continue
        data = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(data, dict):
            for k, v in data.items():
                p = _extract_ltp_value(v)
                if p is not None:
                    norm_k = str(k).replace("NSE_", "").replace("BSE_", "").strip()
                    out[norm_k] = p
                    out[str(k).strip()] = p
        elif isinstance(data, list):
            for row in data:
                if isinstance(row, dict):
                    sid = str(row.get("security_id") or row.get("scrip_code") or "").replace("NSE_", "").strip()
                    p = _extract_ltp_value(row)
                    if sid and p is not None:
                        out[sid] = p
    return out


def _fetch_us_ltp_map(security_ids: list[str], token: str) -> dict[str, float]:
    out: dict[str, float] = {}
    uniq = [s for s in dict.fromkeys(security_ids) if s]
    for i in range(0, len(uniq), 25):
        batch = uniq[i : i + 25]
        url = f"{INDMONEY_GLOBAL_BASE}/v1/market/quotes/ltp?security_ids={urllib.parse.quote(','.join(batch), safe=',')}"
        try:
            payload = _http_get_json(url, token, timeout=15)
        except Exception as exc:
            logger.info("indmoney_us_ltp_fetch_skipped err=%s", exc)
            continue
        data = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(data, dict):
            for k, v in data.items():
                p = _extract_ltp_value(v)
                if p is not None:
                    out[str(k).strip()] = p
        elif isinstance(data, list):
            for row in data:
                if isinstance(row, dict):
                    sid = str(row.get("security_id") or "").strip()
                    p = _extract_ltp_value(row)
                    if sid and p is not None:
                        out[sid] = p
    return out


def _fetch_indstocks_holdings(token: str) -> list[dict[str, Any]]:
    payload = _http_get_json(f"{INDSTOCKS_BASE}/portfolio/holdings", token)
    raw_items = payload.get("data")
    if isinstance(raw_items, dict):
        raw_items = raw_items.get("holdings") or []
    if not isinstance(raw_items, list):
        return []
    sec_ids = [str(r.get("security_id") or "").strip() for r in raw_items if isinstance(r, dict)]
    ltp_map = _fetch_in_ltp_map(sec_ids, token) if sec_ids else {}

    rows: list[dict[str, Any]] = []
    for r in raw_items:
        if not isinstance(r, dict):
            continue
        qty = float(r.get("total_qty") or r.get("quantity") or 0)
        if qty <= 0:
            continue
        sid = str(r.get("security_id") or "").strip()
        sym = str(r.get("symbol") or sid or "UNKNOWN").strip()[:32]
        isin = str(r.get("isin") or "").strip()[:24]
        avg = float(r.get("avg_price") or 0)
        invested = round(qty * avg, 2)
        ltp = ltp_map.get(sid) or _extract_ltp_value(r.get("last_price") or r.get("ltp"))
        cur_val = round(qty * ltp, 2) if ltp is not None else invested
        pnl = round(cur_val - invested, 2)
        pnl_pct = round((pnl / invested) * 100.0, 2) if invested > 0 else 0.0
        rows.append({
            "source": "indstocks",
            "security_id": sid,
            "symbol": sym,
            "isin": isin,
            "quantity": qty,
            "avg_price": round(avg, 4),
            "invested_amount": invested,
            "ltp": round(ltp, 4) if ltp is not None else None,
            "current_value": cur_val,
            "pnl": pnl,
            "pnl_pct": pnl_pct,
            "currency": "INR",
        })
    return rows


def _fetch_indmoney_us_holdings(token: str) -> list[dict[str, Any]]:
    all_raw: list[dict[str, Any]] = []
    offset = 0
    for _ in range(20):
        url = f"{INDMONEY_GLOBAL_BASE}/v1/portfolio?is_active=true&limit=10&offset={offset}"
        payload = _http_get_json(url, token)
        data = payload.get("data") if isinstance(payload, dict) else {}
        if isinstance(data, list):
            chunk = data
            has_more = False
            next_off = 0
        elif isinstance(data, dict):
            chunk = data.get("holdings") or []
            has_more = bool(data.get("has_more"))
            next_off = int(data.get("next_offset") or (offset + len(chunk)))
        else:
            break
        all_raw.extend([x for x in chunk if isinstance(x, dict)])
        if not has_more or not chunk or next_off <= offset:
            break
        offset = next_off

    sec_ids = [str(r.get("security_id") or "").strip() for r in all_raw]
    ltp_map = _fetch_us_ltp_map(sec_ids, token) if sec_ids else {}

    rows: list[dict[str, Any]] = []
    for r in all_raw:
        qty = float(r.get("quantity") or r.get("total_qty") or 0)
        if qty <= 0:
            continue
        sid = str(r.get("security_id") or "").strip()
        sym = str(r.get("symbol") or sid or "UNKNOWN").strip()[:32]
        avg = float(r.get("avg_price") or 0)
        invested = round(float(r.get("invested_amount") or (qty * avg)), 2)
        ltp = ltp_map.get(sid) or _extract_ltp_value(r.get("last_price") or r.get("ltp"))
        cur_val = round(qty * ltp, 2) if ltp is not None else invested
        pnl = round(cur_val - invested, 2)
        pnl_pct = round((pnl / invested) * 100.0, 2) if invested > 0 else 0.0
        rows.append({
            "source": "indmoney_us",
            "security_id": sid,
            "symbol": sym,
            "isin": "",
            "quantity": qty,
            "avg_price": round(avg, 4),
            "invested_amount": invested,
            "ltp": round(ltp, 4) if ltp is not None else None,
            "current_value": cur_val,
            "pnl": pnl,
            "pnl_pct": pnl_pct,
            "currency": "USD",
        })
    return rows


def _ensure_inv_account(db: Database, user_id: int, name: str, currency: str) -> int:
    with db.read() as conn:
        row = conn.execute(
            "SELECT id FROM accounts WHERE owner_type = 'personal' AND owner_user_id = ? "
            "AND account_type = 'investment' AND LOWER(name) = LOWER(?) AND is_active = 1 LIMIT 1",
            (user_id, name),
        ).fetchone()
    if row:
        return int(row["id"])
    now = utc_now()
    with db.write() as conn:
        return int(
            conn.execute(
                "INSERT INTO accounts(name, institution, account_type, owner_type, owner_user_id, "
                "currency, is_active, created_at) VALUES (?, 'INDmoney', 'investment', 'personal', ?, ?, 1, ?)",
                (name, user_id, currency.upper(), now),
            ).lastrowid
        )


def _save_source_holdings(db: Database, user_id: int, source: str, rows: list[dict[str, Any]], synced_at: str) -> None:
    with db.write() as conn:
        conn.execute("DELETE FROM portfolio_holdings WHERE user_id = ? AND source = ?", (user_id, source))
        for r in rows:
            conn.execute(
                "INSERT INTO portfolio_holdings(user_id, source, security_id, symbol, isin, quantity, "
                "avg_price, invested_amount, ltp, current_value, pnl, pnl_pct, currency, synced_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    user_id, source, r["security_id"], r["symbol"], r["isin"], r["quantity"],
                    r["avg_price"], r["invested_amount"], r["ltp"], r["current_value"],
                    r["pnl"], r["pnl_pct"], r["currency"], synced_at,
                ),
            )


def get_portfolio(db: Database, user_id: int, base_currency: str = "INR") -> dict[str, Any]:
    rates = get_fx_rates(db, base_currency)
    with db.read() as conn:
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM portfolio_holdings WHERE user_id = ? ORDER BY source ASC, current_value DESC, symbol ASC",
                (user_id,),
            ).fetchall()
        ]
    total_invested = 0.0
    total_current = 0.0
    in_total = 0.0
    in_stocks_total = 0.0
    mf_total = 0.0
    crypto_total = 0.0
    us_total_usd = 0.0
    us_total_base = 0.0
    last_synced = ""
    for r in rows:
        cur = str(r["currency"] or base_currency).upper()
        inv_b = convert_to_base(float(r["invested_amount"]), cur, rates, base_currency)
        val_b = convert_to_base(float(r["current_value"]), cur, rates, base_currency)
        pnl_b = val_b - inv_b
        r["current_value_base"] = round(val_b, 2)
        r["invested_amount_base"] = round(inv_b, 2)
        r["pnl_base"] = round(pnl_b, 2)
        r["fx_rate_to_base"] = round(float(rates.get(cur, 1.0)), 4) if cur != base_currency.upper() else 1.0
        total_invested += inv_b
        total_current += val_b
        if r["source"] == "indmoney_us":
            us_total_usd += float(r["current_value"])
            us_total_base += val_b
        elif r["source"] == "mutual_funds":
            mf_total += val_b
            in_total += val_b
        elif r["source"] == "crypto":
            crypto_total += val_b
        else:
            in_stocks_total += val_b
            in_total += val_b
        if str(r.get("synced_at") or "") > last_synced:
            last_synced = str(r["synced_at"])
    total_pnl = round(total_current - total_invested, 2)
    total_pnl_pct = round((total_pnl / total_invested) * 100.0, 2) if total_invested > 0 else 0.0
    return {
        "base_currency": base_currency,
        "usd_fx_rate": round(float(rates.get("USD", 0.0)), 4) if base_currency.upper() != "USD" and "USD" in rates else None,
        "last_synced_at": last_synced,
        "count": len(rows),
        "total_invested": round(total_invested, 2),
        "total_current": round(total_current, 2),
        "total_pnl": total_pnl,
        "total_pnl_pct": total_pnl_pct,
        "in_total": round(in_total, 2),
        "in_stocks_total": round(in_stocks_total, 2),
        "mf_total": round(mf_total, 2),
        "crypto_total": round(crypto_total, 2),
        "us_total_usd": round(us_total_usd, 2),
        "us_total_base": round(us_total_base, 2),
        "holdings": rows,
    }


def record_portfolio_daily_snapshot(
    db: Database,
    user_id: int,
    base_currency: str = "INR",
    snap_date: str | None = None,
) -> dict[str, Any]:
    """Upsert today's portfolio total breakdown (in base currency) for daily charting."""
    pf = get_portfolio(db, user_id, base_currency)
    d = snap_date or local_today()
    now = utc_now()
    with db.write() as conn:
        conn.execute(
            "INSERT INTO portfolio_daily_snapshots("
            "user_id, snap_date, in_value_base, us_value_base, mf_value_base, crypto_value_base, "
            "total_invested_base, total_value_base, total_pnl_base, currency, updated_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(user_id, snap_date) DO UPDATE SET "
            "in_value_base = excluded.in_value_base, "
            "us_value_base = excluded.us_value_base, "
            "mf_value_base = excluded.mf_value_base, "
            "crypto_value_base = excluded.crypto_value_base, "
            "total_invested_base = excluded.total_invested_base, "
            "total_value_base = excluded.total_value_base, "
            "total_pnl_base = excluded.total_pnl_base, "
            "currency = excluded.currency, "
            "updated_at = excluded.updated_at",
            (
                int(user_id),
                d,
                float(pf["in_stocks_total"]),
                float(pf["us_total_base"]),
                float(pf["mf_total"]),
                float(pf["crypto_total"]),
                float(pf["total_invested"]),
                float(pf["total_current"]),
                float(pf["total_pnl"]),
                base_currency.upper(),
                now,
            ),
        )
    return {
        "date": d,
        "in_value": float(pf["in_stocks_total"]),
        "us_value": float(pf["us_total_base"]),
        "mf_value": float(pf["mf_total"]),
        "crypto_value": float(pf["crypto_total"]),
        "total_invested": float(pf["total_invested"]),
        "total_value": float(pf["total_current"]),
        "total_pnl": float(pf["total_pnl"]),
    }


def get_portfolio_history(
    db: Database,
    user_id: int,
    days: int = 30,
    base_currency: str = "INR",
) -> dict[str, Any]:
    n = max(7, min(365, int(days or 30)))
    today = local_today()
    with db.read() as conn:
        has_holdings = conn.execute(
            "SELECT 1 FROM portfolio_holdings WHERE user_id = ? LIMIT 1",
            (int(user_id),),
        ).fetchone()
    if has_holdings:
        # Keep today's bar synced with live prices & latest FX rate
        record_portfolio_daily_snapshot(db, int(user_id), base_currency, today)

    with db.read() as conn:
        rows = conn.execute(
            "SELECT snap_date, in_value_base, us_value_base, mf_value_base, crypto_value_base, "
            "total_invested_base, total_value_base, total_pnl_base, currency, updated_at "
            "FROM portfolio_daily_snapshots WHERE user_id = ? "
            "ORDER BY snap_date DESC LIMIT ?",
            (int(user_id), n),
        ).fetchall()
    series = [
        {
            "date": r["snap_date"],
            "in_value": round(float(r["in_value_base"]), 2),
            "us_value": round(float(r["us_value_base"]), 2),
            "mf_value": round(float(r["mf_value_base"]), 2),
            "crypto_value": round(float(r["crypto_value_base"] or 0.0), 2),
            "total_invested": round(float(r["total_invested_base"]), 2),
            "total_value": round(float(r["total_value_base"]), 2),
            "total_pnl": round(float(r["total_pnl_base"]), 2),
        }
        for r in reversed(rows)
    ]
    return {"currency": base_currency.upper(), "days": n, "series": series}


VALID_SOURCES = ("indstocks", "indmoney_us", "mutual_funds", "crypto")


def update_holding(
    db: Database,
    user_id: int,
    holding_id: int,
    payload: dict[str, Any],
    base_currency: str = "INR",
) -> dict[str, Any] | None:
    """Update a single portfolio holding belonging to user_id."""
    import sqlite3

    with db.read() as conn:
        row = conn.execute(
            "SELECT * FROM portfolio_holdings WHERE id = ? AND user_id = ?",
            (holding_id, user_id),
        ).fetchone()
        if not row:
            return None
        existing = dict(row)

    old_source = str(existing["source"] or "indstocks")
    new_source = str(payload.get("source", old_source) or old_source).strip().lower()
    if new_source not in VALID_SOURCES:
        raise ValueError(f"source must be one of: {', '.join(VALID_SOURCES)}")

    new_symbol = str(payload.get("symbol", existing["symbol"]) or existing["symbol"]).strip()[:80]
    if not new_symbol:
        raise ValueError("symbol is required")

    if "currency" in payload and str(payload.get("currency") or "").strip():
        new_currency = str(payload.get("currency")).strip().upper()[:6]
    elif new_source != old_source:
        new_currency = "USD" if new_source == "indmoney_us" else base_currency
    else:
        new_currency = str(existing["currency"] or ("USD" if new_source == "indmoney_us" else base_currency)).upper()

    def _num(key: str, fallback: float | None) -> float | None:
        if key not in payload:
            return fallback
        val = payload.get(key)
        if val is None or str(val).strip() == "":
            return None
        try:
            return float(val)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{key} must be a valid number") from exc

    qty = _num("quantity", float(existing["quantity"] or 0.0))
    qty = max(0.0, float(qty or 0.0))
    avg_price = max(0.0, float(_num("avg_price", float(existing["avg_price"] or 0.0)) or 0.0))
    invested = _num("invested_amount", float(existing["invested_amount"] or 0.0))
    ltp = _num("ltp", float(existing["ltp"]) if existing["ltp"] is not None else None)
    cur_val = _num("current_value", float(existing["current_value"] or 0.0))

    if invested is None:
        invested = round(qty * avg_price, 2) if (qty > 0 and avg_price > 0) else float(existing["invested_amount"] or 0.0)
    if cur_val is None:
        cur_val = round(qty * ltp, 2) if (qty > 0 and ltp is not None) else invested
    invested = max(0.0, round(float(invested), 2))
    cur_val = max(0.0, round(float(cur_val), 2))
    if qty > 0 and avg_price == 0 and invested > 0:
        avg_price = round(invested / qty, 4)
    if ltp is None and qty > 0 and cur_val > 0:
        ltp = round(cur_val / qty, 4)

    pnl = round(cur_val - invested, 2)
    pnl_pct = round((pnl / invested) * 100.0, 2) if invested > 0 else 0.0

    # Clear cached MFAPI schemeCode / security_id when changing asset class so refresh re-resolves cleanly
    if "security_id" in payload:
        new_sec_id = str(payload.get("security_id") or "").strip()
    elif (new_source == "mutual_funds") != (old_source == "mutual_funds"):
        new_sec_id = ""
    else:
        new_sec_id = str(existing.get("security_id") or "")

    new_isin = str(payload.get("isin", existing.get("isin") or "") or "").strip()[:32]
    now = utc_now()

    try:
        with db.write() as conn:
            conn.execute(
                "UPDATE portfolio_holdings SET source = ?, security_id = ?, symbol = ?, isin = ?, "
                "quantity = ?, avg_price = ?, invested_amount = ?, ltp = ?, current_value = ?, "
                "pnl = ?, pnl_pct = ?, currency = ?, synced_at = ? WHERE id = ? AND user_id = ?",
                (
                    new_source, new_sec_id, new_symbol, new_isin,
                    qty, avg_price, invested, ltp, cur_val,
                    pnl, pnl_pct, new_currency, now, holding_id, user_id,
                ),
            )
            updated = dict(
                conn.execute(
                    "SELECT * FROM portfolio_holdings WHERE id = ? AND user_id = ?",
                    (holding_id, user_id),
                ).fetchone()
            )
    except sqlite3.IntegrityError as exc:
        raise ValueError(f"A holding named '{new_symbol}' already exists under {new_source}") from exc

    record_portfolio_daily_snapshot(db, user_id, base_currency)
    return updated


def delete_holding(db: Database, user_id: int, holding_id: int, base_currency: str = "INR") -> bool:
    with db.write() as conn:
        cur = conn.execute(
            "DELETE FROM portfolio_holdings WHERE id = ? AND user_id = ?",
            (holding_id, user_id),
        )
        deleted = cur.rowcount > 0
    if deleted:
        record_portfolio_daily_snapshot(db, user_id, base_currency)
    return deleted


def sync_indmoney_portfolio(
    db: Database,
    user_id: int,
    access_token: str,
    include_in: bool = True,
    include_us: bool = True,
    base_currency: str = "INR",
) -> dict[str, Any]:
    """Fetch INDstocks (IN) and/or INDmoney Global (US) holdings using a one-time access token.

    The access token is NEVER persisted or logged.
    """
    tok = _clean_token(access_token)
    if not tok or len(tok) < 8:
        raise ValueError("Paste a valid INDmoney / INDstocks access token")
    if not include_in and not include_us:
        raise ValueError("Select at least one market (Indian Stocks or US Stocks)")

    synced_at = utc_now()
    ym = local_today()[:7]
    in_result: dict[str, Any] = {"enabled": include_in, "ok": False, "count": 0, "error": ""}
    us_result: dict[str, Any] = {"enabled": include_us, "ok": False, "count": 0, "error": ""}

    if include_in:
        try:
            in_rows = _fetch_indstocks_holdings(tok)
            _save_source_holdings(db, user_id, "indstocks", in_rows, synced_at)
            in_val = round(sum(r["current_value"] for r in in_rows), 2)
            if in_rows:
                acct_id = _ensure_inv_account(db, user_id, "INDstocks (IN)", "INR")
                with db.write() as conn:
                    conn.execute(
                        "UPDATE accounts SET current_balance = ?, balance_updated_at = ? WHERE id = ?",
                        (in_val, synced_at, acct_id),
                    )
                upsert_account_snapshot(db, user_id, acct_id, ym, in_val)
            in_result.update({"ok": True, "count": len(in_rows), "total_value": in_val})
        except Exception as exc:
            in_result["error"] = str(exc)[:240]
            logger.warning("indstocks_sync_failed user=%s err=%s", user_id, in_result["error"])

    if include_us:
        try:
            us_rows = _fetch_indmoney_us_holdings(tok)
            _save_source_holdings(db, user_id, "indmoney_us", us_rows, synced_at)
            us_val = round(sum(r["current_value"] for r in us_rows), 2)
            if us_rows:
                acct_id = _ensure_inv_account(db, user_id, "INDmoney (US)", "USD")
                with db.write() as conn:
                    conn.execute(
                        "UPDATE accounts SET current_balance = ?, balance_updated_at = ? WHERE id = ?",
                        (us_val, synced_at, acct_id),
                    )
                upsert_account_snapshot(db, user_id, acct_id, ym, us_val)
            us_result.update({"ok": True, "count": len(us_rows), "total_value": us_val})
        except Exception as exc:
            us_result["error"] = str(exc)[:240]
            logger.warning("indmoney_us_sync_failed user=%s err=%s", user_id, us_result["error"])

    any_ok = (include_in and in_result["ok"]) or (include_us and us_result["ok"])
    if any_ok:
        record_portfolio_daily_snapshot(db, user_id, base_currency)
    return {
        "ok": any_ok,
        "synced_at": synced_at,
        "in_result": in_result,
        "us_result": us_result,
        "portfolio": get_portfolio(db, user_id, base_currency),
    }


def _call_llm_extract_mf(raw_text: str, settings: Settings, model_name: str) -> tuple[dict[str, Any] | None, str, int]:
    if not settings.openrouter_api_key:
        raise RuntimeError("LLM is not configured (set OPENROUTER_BASE_URL / API key)")
    clipped = (raw_text or "").strip()[:12000]
    use_nuextract = is_nuextract_model(model_name)
    if use_nuextract:
        messages = [
            {"role": "system", "content": NUEXTRACT_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": f"# Template:\n{json.dumps(MF_PORTFOLIO_TEMPLATE, indent=2)}\n\n# Context:\n{clipped}",
            },
        ]
    else:
        messages = [
            {
                "role": "system",
                "content": (
                    "Extract mutual fund / investment portfolio holdings and totals as ONLY a single JSON object "
                    "matching this schema (use null if absent): "
                    + json.dumps(MF_PORTFOLIO_TEMPLATE)
                ),
            },
            {"role": "user", "content": clipped},
        ]
    payload: dict[str, Any] = {
        "model": model_name,
        "temperature": 0,
        "max_tokens": 1400,
        "response_format": {"type": "json_object"},
        "messages": messages,
    }
    if use_nuextract:
        payload["chat_template_kwargs"] = {"enable_thinking": False}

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
    with urllib.request.urlopen(req, timeout=90) as resp:
        outer = json.loads(resp.read().decode("utf-8"))
    msg_obj = outer["choices"][0]["message"]
    content = msg_obj.get("content") or msg_obj.get("reasoning_content") or msg_obj.get("reasoning") or ""
    tokens = int(outer.get("usage", {}).get("total_tokens", 0) or 0)
    model_used = str(outer.get("model") or model_name)
    return _extract_json_object(content), model_used, tokens


def _to_float(val: Any) -> float | None:
    if val in (None, "", "null"):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).replace(",", "").replace("₹", "").replace("INR", "").replace("Rs.", "").replace("Rs", "").strip()
    try:
        return float(s)
    except ValueError:
        return None


PORTFOLIO_SOURCE_META: dict[str, tuple[str, str, str]] = {
    "mutual_funds": ("INDmoney Mutual Funds", "INR", "Mutual Funds Total"),
    "indstocks": ("INDstocks (IN)", "INR", "Indian Stocks Total"),
    "indmoney_us": ("INDmoney (US)", "USD", "US Stocks Total"),
    "crypto": ("Crypto Portfolio", "INR", "Crypto Total"),
}


def extract_and_save_portfolio_text(
    db: Database,
    user_id: int,
    raw_text: str,
    settings: Settings,
    source: str = "mutual_funds",
    base_currency: str = "INR",
) -> dict[str, Any]:
    """Use the configured LLM (NuExtract3/OpenRouter) to extract MF, IN Stocks, US Stocks, or Crypto from pasted text."""
    src = (source or "mutual_funds").strip().lower()
    if src not in PORTFOLIO_SOURCE_META:
        raise ValueError("source must be mutual_funds, indstocks, indmoney_us, or crypto")
    acct_name, src_currency, total_label = PORTFOLIO_SOURCE_META[src]
    txt = (raw_text or "").strip()
    if len(txt) < 5:
        raise ValueError("Paste your portfolio text first")

    active_model = db.get_setting("openrouter_model", "").strip() or settings.openrouter_model
    data, model_used, tokens = _call_llm_extract_mf(txt, settings, active_model)
    if not data:
        raise RuntimeError("Could not extract valid portfolio JSON from pasted text")

    raw_holdings = data.get("holdings") if isinstance(data.get("holdings"), list) else []
    rows: list[dict[str, Any]] = []
    for h in raw_holdings:
        if not isinstance(h, dict):
            continue
        name = str(h.get("name") or "").strip()[:32]
        cur_val = _to_float(h.get("current_value"))
        inv_val = _to_float(h.get("invested_amount"))
        units = _to_float(h.get("units")) or 1.0
        avg_nav = _to_float(h.get("avg_nav"))
        cur_nav = _to_float(h.get("current_nav"))
        if cur_val is None and cur_nav is not None and units > 0:
            cur_val = round(units * cur_nav, 2)
        if inv_val is None and avg_nav is not None and units > 0:
            inv_val = round(units * avg_nav, 2)
        if not name or (cur_val is None and inv_val is None):
            continue
        if cur_val is None:
            cur_val = inv_val or 0.0
        if inv_val is None:
            inv_val = cur_val
        eff_avg = avg_nav if avg_nav is not None else (inv_val / units if units > 0 else 0.0)
        eff_cur = cur_nav if cur_nav is not None else (cur_val / units if units > 0 else None)
        # Guard against LLM dropping scale (e.g. parsing ₹71.21L / ₹71,21,470 as 7121.47 on BTC)
        if units > 0 and inv_val > 0:
            calc_avg = inv_val / units
            if eff_avg <= 0 or eff_avg > calc_avg * 2.0 or eff_avg < calc_avg * 0.5:
                eff_avg = calc_avg
        if units > 0 and cur_val > 0:
            calc_cur = cur_val / units
            if eff_cur is None or eff_cur <= 0 or eff_cur > calc_cur * 2.0 or eff_cur < calc_cur * 0.5:
                eff_cur = calc_cur
        # Normalize verbose crypto labels like 'BTC (Bitcoin)' -> 'BTC' when ticker is unambiguous
        if src == "crypto":
            toks = _extract_crypto_ticker(name)
            if toks:
                name = toks[0].split("-", 1)[0]
        pnl = round(cur_val - inv_val, 2)
        pnl_pct = round((pnl / inv_val) * 100.0, 2) if inv_val > 0 else 0.0
        rows.append({
            "source": src,
            "security_id": "",
            "symbol": name,
            "isin": "",
            "quantity": units if src == "crypto" else round(units, 4),
            "avg_price": round(eff_avg, 4),
            "invested_amount": round(inv_val, 2),
            "ltp": round(eff_cur, 4) if eff_cur is not None else None,
            "current_value": round(cur_val, 2),
            "pnl": pnl,
            "pnl_pct": pnl_pct,
            "currency": src_currency,
        })

    # Fallback when user pastes just overall totals without holding-level breakdown
    if not rows:
        tot_cur = _to_float(data.get("total_current_value"))
        tot_inv = _to_float(data.get("total_invested"))
        if tot_cur is None and tot_inv is None:
            raise ValueError("No portfolio values found in the pasted text")
        if tot_cur is None:
            tot_cur = tot_inv or 0.0
        if tot_inv is None:
            tot_inv = tot_cur
        pnl = round(tot_cur - tot_inv, 2)
        pnl_pct = round((pnl / tot_inv) * 100.0, 2) if tot_inv > 0 else 0.0
        rows.append({
            "source": src,
            "security_id": "",
            "symbol": total_label,
            "isin": "",
            "quantity": 1.0,
            "avg_price": round(tot_inv, 2),
            "invested_amount": round(tot_inv, 2),
            "ltp": round(tot_cur, 2),
            "current_value": round(tot_cur, 2),
            "pnl": pnl,
            "pnl_pct": pnl_pct,
            "currency": src_currency,
        })

    synced_at = utc_now()
    ym = local_today()[:7]
    _save_source_holdings(db, user_id, src, rows, synced_at)
    total_cur = round(sum(r["current_value"] for r in rows), 2)
    total_inv = round(sum(r["invested_amount"] for r in rows), 2)

    acct_id = _ensure_inv_account(db, user_id, acct_name, src_currency)
    with db.write() as conn:
        conn.execute(
            "UPDATE accounts SET current_balance = ?, balance_updated_at = ? WHERE id = ?",
            (total_cur, synced_at, acct_id),
        )
    upsert_account_snapshot(db, user_id, acct_id, ym, total_cur)
    record_portfolio_daily_snapshot(db, user_id, base_currency)

    return {
        "ok": True,
        "source": src,
        "currency": src_currency,
        "count": len(rows),
        "total_invested": total_inv,
        "total_current": total_cur,
        "model": model_used,
        "tokens": tokens,
        "synced_at": synced_at,
        "portfolio": get_portfolio(db, user_id, base_currency),
    }


def extract_and_save_mf_portfolio(
    db: Database,
    user_id: int,
    raw_text: str,
    settings: Settings,
    base_currency: str = "INR",
) -> dict[str, Any]:
    return extract_and_save_portfolio_text(
        db, user_id, raw_text, settings, source="mutual_funds", base_currency=base_currency
    )


# ---------------------------------------------------------------------------
# Free Hourly Market Price Tracking (Yahoo Finance + MFAPI / AMFI)
# ---------------------------------------------------------------------------

def _public_get_json(url: str, timeout: int = 12) -> Any:
    req = urllib.request.Request(
        url,
        method="GET",
        headers={
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 (compatible; HomeLedger/1.0)",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}


def _fetch_yahoo_price(symbol: str) -> float | None:
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?interval=1d&range=1d"
    try:
        data = _public_get_json(url, timeout=12)
        results = ((data or {}).get("chart") or {}).get("result") or []
        if not results:
            return None
        meta = results[0].get("meta") or {}
        for k in ("regularMarketPrice", "chartPreviousClose", "previousClose"):
            val = meta.get(k)
            if isinstance(val, (int, float)) and float(val) > 0:
                return float(val)
    except Exception as exc:
        logger.debug("yahoo_price_miss symbol=%s err=%s", symbol, exc)
    return None


def _extract_crypto_ticker(raw: str) -> list[str]:
    """Extract candidate crypto ticker tokens from strings like 'BTC (Bitcoin)' or 'Bitcoin (BTC)'."""
    s = (raw or "").strip().upper()
    out: list[str] = []

    def _add(tok: str) -> None:
        t = tok.strip().upper()
        if t and t not in ("INR", "USD", "USDT", "USDC", "TOTAL", "CRYPTO") and t not in out:
            out.append(t)

    # e.g. 'BTC-INR', 'ETH-USD'
    if re.fullmatch(r"[A-Z0-9]{2,10}-[A-Z]{3,4}", s):
        _add(s)
        _add(s.split("-", 1)[0])
        return out
    # e.g. 'Bitcoin (BTC)' -> prefer token in parens if short ticker
    m_paren = re.search(r"\(([A-Z0-9]{2,10})\)", s)
    if m_paren:
        _add(m_paren.group(1))
    # e.g. 'BTC (Bitcoin)' or 'XRP / INR' -> leading short ticker
    m_lead = re.match(r"^([A-Z0-9]{2,10})(?:\s|\(|/|-|$)", s)
    if m_lead:
        _add(m_lead.group(1))
    return out


def _search_yahoo_ticker(query: str, source: str, currency: str = "INR") -> str | None:
    """Resolve a human/display stock or crypto name to a Yahoo ticker."""
    raw = (query or "").strip()
    if len(raw) < 2:
        return None
    candidates = [raw]
    # Handle ETF-style prefixes like 'AMC-SILVERETF'
    if "-" in raw:
        tail = raw.split("-")[-1].strip()
        if len(tail) >= 3:
            candidates.append(tail)
    # Handle truncated corporate suffixes like 'ACME PHARMA IND L'
    words = raw.split()
    while len(words) > 2:
        words = words[:-1]
        cand = " ".join(words).strip()
        if len(cand) >= 4 and cand not in candidates:
            candidates.append(cand)

    want_crypto = source == "crypto"
    want_india = source not in ("indmoney_us", "crypto")
    cur_up = (currency or "INR").strip().upper()
    for q in candidates:
        url = f"https://query1.finance.yahoo.com/v1/finance/search?q={urllib.parse.quote(q)}&quotesCount=6&newsCount=0"
        try:
            data = _public_get_json(url, timeout=12)
            quotes = (data or {}).get("quotes") or []
        except Exception as exc:
            logger.debug("yahoo_search_miss q=%r err=%s", q, exc)
            continue
        if not quotes:
            continue
        if want_crypto:
            c_syms = [
                str(x["symbol"]).upper()
                for x in quotes
                if isinstance(x, dict) and str(x.get("quoteType") or "").upper() == "CRYPTOCURRENCY" and x.get("symbol")
            ]
            # Prefer matching currency pair (e.g. -INR or -USD)
            preferred = [s for s in c_syms if s.endswith(f"-{cur_up}")]
            if preferred:
                return preferred[0]
            if c_syms:
                base_tok = c_syms[0].split("-", 1)[0]
                return f"{base_tok}-{cur_up}"
        elif want_india:
            ns = [x["symbol"] for x in quotes if isinstance(x, dict) and str(x.get("symbol") or "").endswith(".NS")]
            if ns:
                return str(ns[0])
            bo = [x["symbol"] for x in quotes if isinstance(x, dict) and str(x.get("symbol") or "").endswith(".BO")]
            if bo:
                return str(bo[0])
        else:
            us = [
                x["symbol"]
                for x in quotes
                if isinstance(x, dict) and x.get("symbol") and "." not in str(x["symbol"])
            ]
            if us:
                return str(us[0])
    return None


def _fetch_stock_ltp(symbol: str, source: str, cached_ticker: str = "", currency: str = "INR") -> tuple[float | None, str]:
    sym = (symbol or "").strip().upper()
    cached = (cached_ticker or "").strip().upper()
    cur = (currency or "INR").strip().upper()
    if not sym or sym in ("UNKNOWN", "INDIAN STOCKS TOTAL", "US STOCKS TOTAL", "CRYPTO TOTAL"):
        return None, cached_ticker

    # 1. Cached resolved Yahoo ticker (e.g. 'HDFCBANK.NS', 'BTC-INR', 'BTC-USD')
    if cached and ((source == "indmoney_us" and cached.isalpha()) or "." in cached or "-" in cached):
        p = _fetch_yahoo_price(cached)
        if p is not None:
            return p, cached

    # 1b. Crypto fast path via Yahoo Finance pairs (handles 'BTC (Bitcoin)', 'Bitcoin (BTC)', 'XRP / INR', etc.)
    if source == "crypto":
        tokens = _extract_crypto_ticker(symbol)
        pair_candidates: list[str] = []
        for t in tokens:
            if "-" in t:
                pair_candidates.append(t)
            else:
                pair_candidates.append(f"{t}-{cur}")
        seen_c: set[str] = set()
        for cand in pair_candidates:
            if cand in seen_c:
                continue
            seen_c.add(cand)
            if cand.endswith("-USD") and cur != "USD":
                continue  # Avoid silently storing USD price as INR
            p = _fetch_yahoo_price(cand)
            if p is not None:
                return p, cand
        # Fallback: Yahoo Finance search for full names like 'Solana' or 'Dogecoin'
        resolved = _search_yahoo_ticker(re.sub(r"\([^)]*\)", "", symbol).strip() or symbol, source, currency=cur)
        if resolved and resolved.endswith(f"-{cur}"):
            p = _fetch_yahoo_price(resolved)
            if p is not None:
                return p, resolved
        return None, cached_ticker

    # 2. Direct ticker fast path
    if source == "indmoney_us":
        if " " not in sym:
            p = _fetch_yahoo_price(sym)
            if p is not None:
                return p, sym
    elif "." in sym:
        p = _fetch_yahoo_price(sym)
        if p is not None:
            return p, sym
    elif " " not in sym and "-" not in sym:
        for suf in (".NS", ".BO"):
            cand = f"{sym}{suf}"
            p = _fetch_yahoo_price(cand)
            if p is not None:
                return p, cand

    # 3. Search fallback for company names / ETF display strings (e.g. 'ACME FIN SERVICES LTD', 'AMC-SILVERETF')
    resolved = _search_yahoo_ticker(symbol, source)
    if resolved:
        p = _fetch_yahoo_price(resolved)
        if p is not None:
            return p, resolved
    return None, cached_ticker


def _resolve_mf_scheme_code(name: str, cached_code: str = "") -> str | None:
    if cached_code and str(cached_code).strip().isdigit():
        return str(cached_code).strip()
    q = " ".join((name or "").split()[:5]).strip()
    if len(q) < 3 or q.lower() == "mutual funds total":
        return None
    try:
        results = _public_get_json(f"https://api.mfapi.in/mf/search?q={urllib.parse.quote(q)}", timeout=12)
        if not isinstance(results, list) or not results:
            return None
        # Prefer Direct Growth if multiple match
        name_low = (name or "").lower()
        scored = []
        for item in results:
            if not isinstance(item, dict) or not item.get("schemeCode"):
                continue
            sname = str(item.get("schemeName") or "").lower()
            score = 0
            if "direct" in sname:
                score += 2
            if "growth" in sname:
                score += 2
            if "direct" not in name_low and "regular" in name_low and "regular" in sname:
                score += 3
            if sname == name_low:
                score += 5
            scored.append((score, str(item["schemeCode"])))
        if not scored:
            return None
        scored.sort(key=lambda x: -x[0])
        return scored[0][1]
    except Exception as exc:
        logger.debug("mfapi_search_miss name=%r err=%s", name, exc)
        return None


def _fetch_mf_nav(scheme_code: str) -> float | None:
    try:
        payload = _public_get_json(f"https://api.mfapi.in/mf/{urllib.parse.quote(scheme_code)}/latest", timeout=12)
        rows = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(rows, list) and rows and isinstance(rows[0], dict):
            val = _to_float(rows[0].get("nav"))
            if val is not None and val > 0:
                return val
    except Exception as exc:
        logger.debug("mfapi_nav_miss code=%s err=%s", scheme_code, exc)
    return None


def refresh_user_market_prices(db: Database, user_id: int, base_currency: str = "INR") -> dict[str, Any]:
    """Refresh live market prices for all stored holdings of `user_id` without any API token."""
    with db.read() as conn:
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM portfolio_holdings WHERE user_id = ?", (int(user_id),)
            ).fetchall()
        ]
    if not rows:
        return {"ok": True, "user_id": user_id, "updated": 0, "skipped": 0, "failed": 0}

    now = utc_now()
    ym = local_today()[:7]
    updated = 0
    skipped = 0
    failed = 0
    touched_sources: set[str] = set()

    for r in rows:
        src = str(r.get("source") or "indstocks")
        sym = str(r.get("symbol") or "").strip()
        qty = float(r.get("quantity") or 0)
        if qty <= 0 or sym.lower().endswith(" total"):
            skipped += 1
            continue

        new_price: float | None = None
        new_sec_id = str(r.get("security_id") or "")
        if src == "mutual_funds":
            code = _resolve_mf_scheme_code(sym, new_sec_id)
            if code:
                new_sec_id = code
                new_price = _fetch_mf_nav(code)
        else:
            new_price, resolved_ticker = _fetch_stock_ltp(
                sym, src, cached_ticker=new_sec_id, currency=str(r.get("currency") or base_currency)
            )
            if resolved_ticker:
                new_sec_id = resolved_ticker

        if new_price is None or new_price <= 0:
            failed += 1
            continue

        inv = float(r.get("invested_amount") or 0)
        cur_val = round(qty * new_price, 2)
        pnl = round(cur_val - inv, 2)
        pnl_pct = round((pnl / inv) * 100.0, 2) if inv > 0 else 0.0
        with db.write() as conn:
            conn.execute(
                "UPDATE portfolio_holdings SET security_id = ?, ltp = ?, current_value = ?, "
                "pnl = ?, pnl_pct = ?, synced_at = ? WHERE id = ?",
                (new_sec_id, round(new_price, 4), cur_val, pnl, pnl_pct, now, int(r["id"])),
            )
        updated += 1
        touched_sources.add(src)

    # Update matching investment account balance & monthly net worth snapshot for each touched source
    for src in touched_sources:
        meta = PORTFOLIO_SOURCE_META.get(src)
        if not meta:
            continue
        acct_name, src_cur, _ = meta
        with db.read() as conn:
            tot = float(
                conn.execute(
                    "SELECT COALESCE(SUM(current_value), 0) AS s FROM portfolio_holdings WHERE user_id = ? AND source = ?",
                    (int(user_id), src),
                ).fetchone()["s"]
            )
        acct_id = _ensure_inv_account(db, int(user_id), acct_name, src_cur)
        with db.write() as conn:
            conn.execute(
                "UPDATE accounts SET current_balance = ?, balance_updated_at = ? WHERE id = ?",
                (round(tot, 2), now, acct_id),
            )
        upsert_account_snapshot(db, int(user_id), acct_id, ym, round(tot, 2))

    if updated:
        record_portfolio_daily_snapshot(db, int(user_id), base_currency)
        logger.info("market_price_refresh user=%s updated=%d failed=%d skipped=%d", user_id, updated, failed, skipped)
    return {
        "ok": True,
        "user_id": int(user_id),
        "updated": updated,
        "skipped": skipped,
        "failed": failed,
        "synced_at": now,
        "portfolio": get_portfolio(db, int(user_id), base_currency),
    }


def refresh_all_market_prices(db: Database, base_currency: str = "INR") -> dict[str, Any]:
    try:
        from .bookkeeping import refresh_fx_rates

        fx_res = refresh_fx_rates(db, base_currency)
    except Exception as exc:
        logger.warning("hourly_fx_refresh_failed err=%s", exc)
        fx_res = {"ok": False, "updated_count": 0}
    with db.read() as conn:
        uids = [int(r["user_id"]) for r in conn.execute("SELECT DISTINCT user_id FROM portfolio_holdings").fetchall()]
    results = [refresh_user_market_prices(db, uid, base_currency) for uid in uids]
    return {
        "ok": True,
        "users": len(uids),
        "updated": sum(r["updated"] for r in results),
        "failed": sum(r["failed"] for r in results),
        "fx_updated": fx_res.get("updated_count", 0),
    }
