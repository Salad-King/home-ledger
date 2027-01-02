from __future__ import annotations

import json
import logging
import mimetypes
import re
import secrets
from datetime import date, datetime, timedelta, timezone
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .analytics import get_dashboard_breakdown, get_dashboard_summary
from .auth import create_session_token, hash_password, verify_password, verify_session_token
from .billing import evaluate_autopay_bill, format_money, match_all_pending_bills, match_transaction_to_bills, run_daily_bill_reminders
from .bookkeeping import (
    PRESET_TAGS,
    apply_merchant_rules_to_txn,
    check_budget_alerts,
    commit_statement_import,
    delete_budget,
    delete_merchant_rule,
    detect_anomalies_for_user,
    detect_recurring,
    export_transactions_csv,
    get_budgets_with_spend,
    get_fx_rates,
    get_fy_summary,
    get_trends,
    list_merchant_rules,
    normalize_tags,
    preview_statement_import,
    refresh_fx_rates,
    upsert_account_snapshot,
    upsert_budget,
    upsert_fx_rate,
    upsert_merchant_rule,
)
from .config import Settings
from .db import Database, utc_now
from .demo import seed_demo_data
from .examples import delete_example, list_examples, upsert_example
from .gamification import (
    _count_visible_needs_review,
    claim_daily_checkin,
    delete_home_challenge,
    get_gamification_snapshot,
    local_today,
    safe_record_gamification,
    update_preferences,
    upsert_home_challenge,
)
from .imap_sync import (
    _advance_balance_updated_at,
    _compute_balance_delta,
    _date_or_ts_to_utc_iso,
    _reconcile_txn_balance_change,
    _revert_txn_balance_delta,
    apply_admin_review_to_email_log,
    preview_mailbox_emails,
    process_email_message,
    reprocess_email_log,
    sync_all_mailboxes,
    sync_mailbox,
)
from .llm import fetch_openrouter_models
from .deposits import create_deposit, delete_deposit, list_deposits, update_deposit
from .indmoney import (
    delete_holding,
    extract_and_save_portfolio_text,
    get_portfolio,
    get_portfolio_history,
    refresh_user_market_prices,
    sync_indmoney_portfolio,
    update_holding,
)
from .log_buffer import get_recent_logs, install_log_buffer
from .parser import compute_bill_dedup_hash, compute_txn_dedup_hash
from .splits import (
    delete_transaction_split,
    get_splits_for_transactions,
    get_splits_overview,
    set_split_settled,
    upsert_transaction_split,
)
from .timeline import (
    DEFAULT_RADIUS_METERS,
    DEFAULT_WINDOW_MINUTES,
    clear_user_timeline,
    correlate_user_transactions,
    delete_saved_place,
    get_local_tz,
    get_map_transactions,
    get_place_spend_summary,
    get_timeline_status,
    import_timeline_data,
    parse_iso_timestamp,
    upsert_saved_place,
)
from .transfers import apply_counterparty_transfer_check, reconcile_internal_transfers

logger = logging.getLogger(__name__)

SESSION_COOKIE = "hl_session"

TXN_TYPE_DEFAULTS: dict[str, tuple[str | None, str]] = {
    "expense": ("debit", "General"),
    "income": ("credit", "Income"),
    "credit": ("credit", "Credit"),
    "investment": ("debit", "Investments"),
    "bill_payment": ("debit", "Bill Payment"),
    "refunded": ("credit", "Refunded"),
    "self_transfer": (None, "Transfer"),
    "settlement": (None, "Settlement"),
    "borrowed": (None, "Borrowed"),
}
VALID_TXN_TYPES = tuple(TXN_TYPE_DEFAULTS.keys())


class AppContext:
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings


def _merge_gamification_deltas(deltas: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not deltas:
        return None
    if len(deltas) == 1:
        return deltas[0]
    merged: dict[str, Any] = {
        "xp_gained": 0,
        "events": [],
        "new_badges": [],
        "level_up": None,
        "quests_completed": [],
    }
    for d in deltas:
        merged["xp_gained"] += int(d.get("xp_gained") or 0)
        merged["events"].extend(d.get("events") or [])
        merged["new_badges"].extend(d.get("new_badges") or [])
        merged["quests_completed"].extend(d.get("quests_completed") or [])
        if d.get("level_up"):
            merged["level_up"] = d["level_up"]
    return merged


def make_handler(ctx: AppContext) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            # Keep logs concise and quiet during tests
            return

        # --- Helpers ---
        def _send_json(
            self,
            status: int,
            payload: Any,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _send_error(self, status: int, message: str) -> None:
            self._send_json(status, {"error": message})

        def _read_json(self, max_bytes: int = 2_000_000) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if length == 0:
                return {}
            if length > max_bytes:
                raise ValueError("Payload too large")
            raw = self.rfile.read(length)
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("Expected JSON object")
            return data

        def _cookie_header(self, token: str, max_age: int) -> str:
            parts = [
                f"{SESSION_COOKIE}={token}",
                "Path=/",
                "HttpOnly",
                "SameSite=Lax",
                f"Max-Age={max_age}",
            ]
            if ctx.settings.cookie_secure:
                parts.append("Secure")
            return "; ".join(parts)

        def _get_current_user(self) -> dict[str, Any] | None:
            token = ""
            auth_hdr = self.headers.get("Authorization") or ""
            if auth_hdr.lower().startswith("bearer "):
                token = auth_hdr[7:].strip()
            if not token:
                cookie_hdr = self.headers.get("Cookie")
                if cookie_hdr:
                    jar = cookies.SimpleCookie()
                    jar.load(cookie_hdr)
                    if SESSION_COOKIE in jar:
                        token = jar[SESSION_COOKIE].value
            payload = verify_session_token(token, ctx.settings.secret_key)
            if not payload:
                return None
            with ctx.db.read() as conn:
                row = conn.execute(
                    "SELECT id, username, display_name, email, role, ntfy_topic, telegram_chat_id, "
                    "webhook_url, default_split_mode, created_at FROM users WHERE id = ?",
                    (int(payload["uid"]),),
                ).fetchone()
            return dict(row) if row else None

        def _require_user(self) -> dict[str, Any] | None:
            user = self._get_current_user()
            if not user:
                self._send_error(401, "Authentication required")
                return None
            return user

        def _require_admin(self, user: dict[str, Any]) -> bool:
            if (user.get("role") or "member") != "admin":
                self._send_error(403, "Admin access required")
                return False
            return True

        def _serve_static(self, req_path: str) -> None:
            web_dir = ctx.settings.web_dir.resolve()
            rel = req_path.lstrip("/") or "index.html"
            target = (web_dir / rel).resolve()
            if not str(target).startswith(str(web_dir)) or not target.is_file():
                target = web_dir / "index.html"
            if not target.is_file():
                self._send_error(404, "Frontend assets not found")
                return
            mime, _ = mimetypes.guess_type(str(target))
            if target.suffix == ".js":
                mime = "application/javascript; charset=utf-8"
            elif target.suffix == ".css":
                mime = "text/css; charset=utf-8"
            elif target.suffix == ".json":
                mime = "application/manifest+json; charset=utf-8"
            elif target.suffix == ".svg":
                mime = "image/svg+xml"
            data = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mime or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_OPTIONS(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/api/health":
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self._send_error(404, "Not found")

        # --- Route dispatch ---
        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = {k: v[0] for k, v in parse_qs(parsed.query).items()}

            if not path.startswith("/api/"):
                self._serve_static(path)
                return

            if path == "/api/health":
                self._send_json(
                    200,
                    {"ok": True, "service": "hearthledger"},
                    extra_headers={"Access-Control-Allow-Origin": "*"},
                )
                return

            if path == "/api/auth/status":
                with ctx.db.read() as conn:
                    cnt = conn.execute("SELECT COUNT(*) AS cnt FROM users").fetchone()["cnt"]
                user = self._get_current_user()
                self._send_json(
                    200,
                    {
                        "needs_setup": cnt == 0,
                        "authenticated": user is not None,
                        "user": user,
                        "default_currency": ctx.settings.default_currency,
                        "openrouter_configured": bool(ctx.settings.openrouter_api_key),
                        "openrouter_model": ctx.db.get_setting("openrouter_model", "").strip() or ctx.settings.openrouter_model,
                    },
                )
                return

            user = self._require_user()
            if not user:
                return

            if path == "/api/settings/llm":
                if not self._require_admin(user):
                    return
                saved = ctx.db.get_setting("openrouter_model", "").strip()
                fallback_on = ctx.db.get_setting("llm_fallback_enabled", "1").strip() not in ("0", "false", "no")
                default_on = ctx.db.get_setting("llm_default_extractor", "1").strip() not in ("0", "false", "no")
                self._send_json(
                    200,
                    {
                        "openrouter_configured": bool(ctx.settings.openrouter_api_key),
                        "openrouter_model": saved or ctx.settings.openrouter_model,
                        "env_default_model": ctx.settings.openrouter_model,
                        "is_overridden": bool(saved),
                        "llm_fallback_enabled": fallback_on,
                        "llm_default_extractor": default_on,
                    },
                )
                return

            if path == "/api/settings/llm/models":
                if not self._require_admin(user):
                    return
                try:
                    models = fetch_openrouter_models(ctx.settings, limit=150)
                    self._send_json(200, {"models": models})
                except Exception as exc:
                    self._send_error(502, f"Could not fetch OpenRouter models: {exc}")
                return

            if path == "/api/users":
                with ctx.db.read() as conn:
                    rows = conn.execute(
                        "SELECT id, username, display_name, email, role, ntfy_topic, telegram_chat_id, "
                        "webhook_url, default_split_mode FROM users ORDER BY id ASC"
                    ).fetchall()
                # Hide partner's webhook/telegram identifiers from non-admin members
                is_admin = (user.get("role") or "member") == "admin"
                out = []
                for r in rows:
                    d = dict(r)
                    if not is_admin and d["id"] != user["id"]:
                        d["ntfy_topic"] = ""
                        d["telegram_chat_id"] = ""
                        d["webhook_url"] = ""
                    out.append(d)
                self._send_json(200, {"users": out})
                return

            if path == "/api/dashboard":
                self._send_json(200, get_dashboard_summary(ctx.db, user["id"], qs.get("month")))
                return

            if path == "/api/dashboard/breakdown":
                try:
                    data = get_dashboard_breakdown(ctx.db, user["id"], qs.get("metric", ""), qs.get("month"))
                    self._send_json(200, data)
                except ValueError as exc:
                    self._send_error(400, str(exc))
                return

            if path == "/api/gamification":
                try:
                    snap = get_gamification_snapshot(ctx.db, user["id"], month=qs.get("month"))
                    self._send_json(200, {"ok": True, **snap})
                except ValueError as exc:
                    self._send_error(400, str(exc))
                return

            if path == "/api/accounts":
                with ctx.db.read() as conn:
                    rows = conn.execute(
                        """
                        SELECT a.*, u.display_name AS owner_name
                        FROM accounts a
                        LEFT JOIN users u ON u.id = a.owner_user_id
                        WHERE a.is_active = 1 AND (a.owner_type = 'joint' OR a.owner_user_id = ?)
                        ORDER BY CASE WHEN a.owner_type = 'joint' THEN 0 ELSE 1 END, a.name ASC
                        """,
                        (user["id"],),
                    ).fetchall()
                self._send_json(200, {"accounts": [dict(r) for r in rows]})
                return

            if path == "/api/transactions":
                scope = qs.get("scope", "all")  # all | home | personal
                month = qs.get("month", "")
                account_id = qs.get("account_id", "")
                category_type = qs.get("category_type", "")
                q = (qs.get("q") or "").strip().lower()
                limit = min(500, max(1, int(qs.get("limit", "200") or 200)))

                where = ["(a.owner_type = 'joint' OR t.is_shared = 1 OR t.owner_user_id = ?)"]
                params: list[Any] = [user["id"]]

                if scope == "home":
                    where.append("(a.owner_type = 'joint' OR t.is_shared = 1)")
                elif scope == "personal":
                    where.append("(a.owner_type = 'personal' AND a.owner_user_id = ?)")
                    params.append(user["id"])

                if month:
                    where.append("t.txn_date LIKE ?")
                    params.append(f"{month}%")
                if account_id.isdigit():
                    where.append("t.account_id = ?")
                    params.append(int(account_id))
                if category_type:
                    where.append("t.category_type = ?")
                    params.append(category_type)
                if qs.get("needs_review") == "1":
                    where.append("COALESCE(e.needs_review, 0) = 1")
                tag_f = (qs.get("tag") or "").strip().lower()
                if tag_f:
                    where.append("LOWER(COALESCE(t.tags, '')) LIKE ?")
                    params.append(f"%{tag_f}%")
                if qs.get("show_card_acks") != "1":
                    # Hide redundant credit-card payment acknowledgment row (bank outflow row already shows the payment once)
                    where.append("NOT (COALESCE(t.transfer_kind, '') = 'card_payment' AND t.direction = 'credit' AND t.category_type = 'self_transfer')")
                if q:
                    where.append(
                        "(LOWER(t.merchant) LIKE ? OR LOWER(t.description) LIKE ? OR LOWER(t.category) LIKE ? "
                        "OR LOWER(COALESCE(t.notes, '')) LIKE ? OR LOWER(COALESCE(t.tags, '')) LIKE ? "
                        "OR CAST(t.amount AS TEXT) LIKE ? OR t.txn_date LIKE ? "
                        "OR LOWER(a.name) LIKE ? OR LOWER(a.identifier) LIKE ?)"
                    )
                    like = f"%{q}%"
                    params.extend([like, like, like, like, like, like, like, like, like])

                sql = f"""
                    SELECT t.*, a.name AS account_name, a.identifier AS account_identifier,
                           a.owner_type AS account_owner_type,
                           a.current_balance AS account_current_balance,
                           a.account_type, u.display_name AS owner_name,
                           e.received_at AS email_received_at,
                           e.id AS email_log_id,
                           e.sender AS email_sender,
                           e.subject AS email_subject,
                           COALESCE(e.needs_review, 0) AS needs_review,
                           COALESCE(e.review_reason, '') AS review_reason
                    FROM transactions t
                    JOIN accounts a ON a.id = t.account_id
                    LEFT JOIN users u ON u.id = t.owner_user_id
                    LEFT JOIN email_logs e ON e.id = t.raw_email_id
                    WHERE {' AND '.join(where)}
                    ORDER BY t.txn_date DESC, COALESCE(NULLIF(t.txn_ts, ''), '') DESC, COALESCE(NULLIF(t.txn_time, ''), '') DESC, t.id DESC
                    LIMIT ?
                """
                params.append(limit)
                with ctx.db.read() as conn:
                    rows = conn.execute(sql, params).fetchall()
                    story_links: dict[int, list[dict[str, Any]]] = {}
                    for sr in conn.execute(
                        """
                        SELECT st.transaction_id, s.id, s.title
                        FROM story_transactions st
                        JOIN stories s ON s.id = st.story_id
                        WHERE s.is_shared = 1 OR s.owner_user_id = ?
                        ORDER BY s.title ASC
                        """,
                        (user["id"],),
                    ).fetchall():
                        story_links.setdefault(int(sr["transaction_id"]), []).append(
                            {"id": int(sr["id"]), "title": sr["title"]}
                        )
                items = []
                txn_ids = [int(r["id"]) for r in rows]
                split_map = get_splits_for_transactions(ctx.db, txn_ids, user["id"])
                anomaly_map = detect_anomalies_for_user(ctx.db, user["id"], month=month)
                from datetime import datetime as _dt
                local_tz = get_local_tz()
                # Compute balance-after-transaction for accounts that maintain a balance/available limit
                bal_accts: dict[int, float] = {}
                for r in rows:
                    if r["account_current_balance"] is not None:
                        bal_accts[int(r["account_id"])] = float(r["account_current_balance"])
                bal_map: dict[int, tuple[float, str]] = {}
                if bal_accts:
                    ph = ",".join("?" for _ in bal_accts)
                    with ctx.db.read() as conn:
                        hist_rows = conn.execute(
                            f"""
                            SELECT t.id, t.account_id, t.direction, t.category_type, t.transfer_kind,
                                   t.amount, t.available_balance, t.balance_delta, a.account_type
                            FROM transactions t
                            JOIN accounts a ON a.id = t.account_id
                            WHERE t.account_id IN ({ph})
                            ORDER BY t.txn_date DESC, COALESCE(NULLIF(t.txn_ts, ''), '') DESC,
                                     COALESCE(NULLIF(t.txn_time, ''), '') DESC, t.id DESC
                            """,
                            list(bal_accts.keys()),
                        ).fetchall()
                    by_acct: dict[int, list[Any]] = {}
                    for hr in hist_rows:
                        by_acct.setdefault(int(hr["account_id"]), []).append(hr)
                    for aid, cur_bal in bal_accts.items():
                        running = float(cur_bal)
                        for tr in by_acct.get(aid, []):
                            if tr["available_balance"] is not None:
                                bal_after = round(float(tr["available_balance"]), 2)
                                bal_src = "email"
                                running = bal_after
                            else:
                                bal_after = round(running, 2)
                                bal_src = "computed"
                            bal_map[int(tr["id"])] = (bal_after, bal_src)
                            delta = tr["balance_delta"]
                            if delta is None:
                                delta = _compute_balance_delta(
                                    tr["account_type"],
                                    tr["direction"],
                                    tr["category_type"],
                                    tr["amount"],
                                    tr["transfer_kind"] or "",
                                )
                            running = round(running - float(delta or 0.0), 2)

                for r in rows:
                    d = dict(r)
                    if not (d.get("txn_time") or "").strip() and d.get("email_received_at"):
                        rp = parse_iso_timestamp(d["email_received_at"])
                        if rp:
                            d["txn_time"] = _dt.fromtimestamp(rp[1], tz=local_tz).strftime("%H:%M")
                    d["is_shared"] = bool(d["is_shared"])
                    d["can_toggle_share"] = d["account_owner_type"] == "personal" and d["owner_user_id"] == user["id"]
                    d["stories"] = story_links.get(int(d["id"]), [])
                    d["split"] = split_map.get(int(d["id"]))
                    d["anomalies"] = anomaly_map.get(int(d["id"]), [])
                    bal_entry = bal_map.get(int(d["id"]))
                    d["balance_after"] = bal_entry[0] if bal_entry else None
                    d["balance_after_source"] = bal_entry[1] if bal_entry else ""
                    # Strict privacy: never expose partner's Timeline location even on shared/joint txns
                    if d.get("location_visit_user_id") is not None and int(d["location_visit_user_id"]) != int(user["id"]):
                        d["location_lat"] = None
                        d["location_lng"] = None
                        d["location_label"] = ""
                        d["location_semantic_type"] = ""
                        d["location_place_id"] = ""
                        d["location_match_type"] = ""
                        d["location_offset_min"] = None
                        d["location_visit_id"] = None
                        d["location_visit_user_id"] = None
                    items.append(d)
                with ctx.db.read() as conn:
                    needs_review_count = _count_visible_needs_review(conn, user["id"])
                self._send_json(
                    200,
                    {
                        "transactions": items,
                        "needs_review_count": needs_review_count,
                        "anomaly_count": sum(1 for x in items if x.get("anomalies")),
                        "preset_tags": list(PRESET_TAGS),
                    },
                )
                return

            if path == "/api/export/transactions.csv":
                csv_data = export_transactions_csv(
                    ctx.db,
                    user["id"],
                    scope=qs.get("scope", "all"),
                    month=qs.get("month", ""),
                    fy=qs.get("fy", ""),
                    account_id=qs.get("account_id", ""),
                    category_type=qs.get("category_type", ""),
                    tag=qs.get("tag", ""),
                    q=qs.get("q", ""),
                )
                body_bytes = csv_data.encode("utf-8")
                fname = f"homeledger-{qs.get('fy') or qs.get('month') or 'all'}.csv"
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                self.send_header("Content-Length", str(len(body_bytes)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body_bytes)
                return

            if path == "/api/merchant-rules":
                self._send_json(200, {"rules": list_merchant_rules(ctx.db, user["id"])})
                return

            if path == "/api/budgets":
                ym = qs.get("month") or date.today().isoformat()[:7]
                self._send_json(200, get_budgets_with_spend(ctx.db, user["id"], ym, ctx.settings.default_currency))
                return

            if path == "/api/recurring":
                self._send_json(200, detect_recurring(ctx.db, user["id"], ctx.settings.default_currency))
                return

            if path == "/api/trends":
                ym = qs.get("month") or date.today().isoformat()[:7]
                scope = qs.get("scope", "all")
                if scope not in ("all", "home", "personal"):
                    scope = "all"
                try:
                    n_months = int(qs.get("months") or 6)
                except ValueError:
                    n_months = 6
                self._send_json(200, get_trends(ctx.db, user["id"], ym, n_months, ctx.settings.default_currency, scope=scope))
                return

            if path == "/api/fy-summary":
                today_d = date.today()
                default_fy = today_d.year if today_d.month >= 4 else today_d.year - 1
                try:
                    fy_year = int(qs.get("fy") or default_fy)
                except ValueError:
                    fy_year = default_fy
                self._send_json(200, get_fy_summary(ctx.db, user["id"], fy_year, ctx.settings.default_currency))
                return

            if path == "/api/fx-rates":
                self._send_json(
                    200,
                    {"base_currency": ctx.settings.default_currency, "rates": get_fx_rates(ctx.db, ctx.settings.default_currency)},
                )
                return

            if path == "/api/indmoney/portfolio":
                self._send_json(200, get_portfolio(ctx.db, user["id"], ctx.settings.default_currency))
                return

            if path == "/api/indmoney/history":
                try:
                    days = int(qs.get("days") or 30)
                except ValueError:
                    days = 30
                self._send_json(200, get_portfolio_history(ctx.db, user["id"], days=days, base_currency=ctx.settings.default_currency))
                return

            if path == "/api/deposits":
                self._send_json(200, list_deposits(ctx.db, user["id"], ctx.settings.default_currency))
                return

            if path == "/api/splits":
                self._send_json(200, get_splits_overview(ctx.db, user["id"], qs.get("month")))
                return

            if path == "/api/timeline/status":
                self._send_json(200, get_timeline_status(ctx.db, user["id"]))
                return

            if path == "/api/timeline/summary":
                places = get_place_spend_summary(ctx.db, user["id"], qs.get("month"))
                self._send_json(200, {"month": qs.get("month") or "", "places": places})
                return

            if path == "/api/timeline/map":
                scope = qs.get("scope", "all")
                if scope not in ("all", "home", "personal"):
                    scope = "all"
                include_all = qs.get("all_types") == "1"
                data = get_map_transactions(
                    ctx.db,
                    user["id"],
                    month=qs.get("month"),
                    scope=scope,
                    include_all_types=include_all,
                )
                self._send_json(200, data)
                return

            if path == "/api/stories":
                with ctx.db.read() as conn:
                    srows = conn.execute(
                        """
                        SELECT s.*, u.display_name AS owner_name
                        FROM stories s
                        LEFT JOIN users u ON u.id = s.owner_user_id
                        WHERE s.is_shared = 1 OR s.owner_user_id = ?
                        ORDER BY CASE WHEN s.status = 'open' THEN 0 ELSE 1 END, s.updated_at DESC, s.id DESC
                        """,
                        (user["id"],),
                    ).fetchall()
                    out_stories = []
                    for sr in srows:
                        sd = dict(sr)
                        sd["is_shared"] = bool(sd["is_shared"])
                        sd["exclude_from_totals"] = bool(sd["exclude_from_totals"])
                        sd["can_edit"] = sd["owner_user_id"] == user["id"]
                        txns = conn.execute(
                            """
                            SELECT t.id, t.txn_date, t.amount, t.currency, t.direction, t.category_type,
                                   t.merchant, t.description, a.name AS account_name, a.identifier AS account_identifier,
                                   st.note AS story_note
                            FROM story_transactions st
                            JOIN transactions t ON t.id = st.transaction_id
                            JOIN accounts a ON a.id = t.account_id
                            WHERE st.story_id = ?
                              AND (a.owner_type = 'joint' OR t.is_shared = 1 OR t.owner_user_id = ?)
                            ORDER BY t.txn_date ASC, t.id ASC
                            """,
                            (sd["id"], user["id"]),
                        ).fetchall()
                        txn_list = [dict(tr) for tr in txns]
                        total_debit = sum(float(x["amount"]) for x in txn_list if x["direction"] == "debit")
                        total_credit = sum(float(x["amount"]) for x in txn_list if x["direction"] == "credit")
                        sd["transactions"] = txn_list
                        sd["total_debit"] = round(total_debit, 2)
                        sd["total_credit"] = round(total_credit, 2)
                        sd["net"] = round(total_credit - total_debit, 2)
                        sd["txn_count"] = len(txn_list)
                        out_stories.append(sd)
                self._send_json(200, {"stories": out_stories})
                return

            if path == "/api/card-aliases":
                uid = user["id"]
                now = utc_now()
                # Also backfill unseen 4-digit identifiers already present in visible bills / email_logs
                with ctx.db.read() as conn:
                    known_idents = {
                        (r["identifier"] or "").strip().lower()
                        for r in conn.execute(
                            "SELECT identifier FROM accounts WHERE is_active = 1 AND identifier != '' "
                            "AND (owner_type = 'joint' OR owner_user_id = ?)",
                            (uid,),
                        ).fetchall()
                    }
                    bill_candidates = conn.execute(
                        "SELECT account_identifier, biller_name, is_shared, assigned_to_user_id, created_at "
                        "FROM bills WHERE account_identifier != '' AND (is_shared = 1 OR assigned_to_user_id = ?)",
                        (uid,),
                    ).fetchall()
                with ctx.db.write() as conn:
                    for bc in bill_candidates:
                        raw_id = (bc["account_identifier"] or "").strip()
                        if len(raw_id) < 4 or not raw_id[-4:].isdigit():
                            continue
                        id4 = raw_id[-4:]
                        if id4.lower() in known_idents:
                            continue
                        is_sh = 1 if bc["is_shared"] else 0
                        eff_u = None if is_sh else uid
                        akey = f"{id4}|{eff_u or 0}|{is_sh}"
                        ts = bc["created_at"] or now
                        conn.execute(
                            "INSERT OR IGNORE INTO card_aliases("
                            "alias_key, identifier, account_id, institution, sample_merchant, sample_subject, "
                            "owner_user_id, is_shared, first_seen_at, last_seen_at"
                            ") VALUES (?, ?, NULL, '', ?, '', ?, ?, ?, ?)",
                            (akey, id4, (bc["biller_name"] or "")[:80], eff_u, is_sh, ts, ts),
                        )
                with ctx.db.read() as conn:
                    rows = conn.execute(
                        """
                        SELECT ca.*, a.name AS account_name, a.identifier AS account_identifier, a.account_type AS account_type
                        FROM card_aliases ca
                        LEFT JOIN accounts a ON a.id = ca.account_id
                        WHERE ca.is_shared = 1 OR ca.owner_user_id = ?
                        ORDER BY CASE WHEN ca.account_id IS NULL THEN 0 ELSE 1 END, ca.last_seen_at DESC
                        """,
                        (uid,),
                    ).fetchall()
                aliases = []
                for r in rows:
                    d = dict(r)
                    d["is_shared"] = bool(d["is_shared"])
                    aliases.append(d)
                self._send_json(200, {"card_aliases": aliases})
                return

            if path == "/api/bills":
                status_filter = qs.get("status", "active")  # active | all | paid | silenced
                include_autopay = qs.get("include_autopay", "").lower() in ("1", "true", "yes")
                where = ["(b.is_shared = 1 OR b.assigned_to_user_id = ?)"]
                params = [user["id"]]
                if status_filter == "active":
                    where.append("b.status IN ('pending', 'partial')")
                elif status_filter == "paid":
                    where.append("b.status = 'paid'")
                with ctx.db.read() as conn:
                    rows = conn.execute(
                        f"""
                        SELECT b.*, u.display_name AS assigned_name, a.name AS account_name,
                               a.current_balance AS account_balance
                        FROM bills b
                        LEFT JOIN users u ON u.id = b.assigned_to_user_id
                        LEFT JOIN accounts a ON a.id = b.account_id
                        WHERE {' AND '.join(where)}
                        ORDER BY CASE WHEN b.status = 'paid' THEN 1 ELSE 0 END, b.due_date ASC
                        """,
                        params,
                    ).fetchall()
                today = date.today()
                out = []
                hidden_autopay_count = 0
                for r in rows:
                    d = dict(r)
                    d["is_shared"] = bool(d["is_shared"])
                    d["remaining_due"] = round(max(0.0, float(d["total_amount_due"]) - float(d["paid_amount"])), 2)
                    try:
                        d["days_until_due"] = (date.fromisoformat(d["due_date"]) - today).days
                    except ValueError:
                        d["days_until_due"] = None
                    sil = (d.get("silenced_until") or "").strip()
                    d["is_silenced"] = sil == "forever" or (bool(sil) and sil >= today.isoformat())
                    ap = evaluate_autopay_bill(d, d.get("account_balance"), today=today)
                    d["is_autopay"] = ap["is_autopay"]
                    d["autopay_state"] = ap["state"]
                    d["autopay_reason"] = ap["reason"]
                    d["autopay_visible"] = ap["actionable"]
                    if status_filter == "active" and not include_autopay and ap["is_autopay"] and not ap["actionable"]:
                        hidden_autopay_count += 1
                        continue
                    out.append(d)
                self._send_json(200, {"bills": out, "hidden_autopay_count": hidden_autopay_count})
                return

            if path == "/api/alerts":
                with ctx.db.read() as conn:
                    rows = conn.execute(
                        """
                        SELECT al.*, b.biller_name, b.status AS bill_status, b.total_amount_due, b.paid_amount
                        FROM alerts al
                        LEFT JOIN bills b ON b.id = al.bill_id
                        WHERE al.user_id = ?
                        ORDER BY al.created_at DESC, al.id DESC
                        LIMIT 100
                        """,
                        (user["id"],),
                    ).fetchall()
                self._send_json(200, {"alerts": [dict(r) for r in rows]})
                return

            if path == "/api/mailboxes":
                if not self._require_admin(user):
                    return
                with ctx.db.read() as conn:
                    rows = conn.execute(
                        """
                        SELECT m.id, m.label, m.owner_type, m.owner_user_id, u.display_name AS owner_name,
                               m.imap_host, m.imap_port, m.imap_user,
                               m.password_env, m.folder, m.subject_filter, m.body_filter, m.filter_match,
                               m.use_ssl, m.default_account_id, m.last_uid, m.last_synced_at,
                               m.last_error, m.enabled, m.created_at,
                               CASE WHEN m.password_value != '' THEN 1 ELSE 0 END AS has_db_password
                        FROM mailboxes m
                        LEFT JOIN users u ON u.id = m.owner_user_id
                        ORDER BY m.id ASC
                        """
                    ).fetchall()
                self._send_json(200, {"mailboxes": [dict(r) for r in rows]})
                return

            if path == "/api/regex-rules":
                if not self._require_admin(user):
                    return
                with ctx.db.read() as conn:
                    rows = conn.execute(
                        "SELECT * FROM regex_rules ORDER BY enabled DESC, hits DESC, id DESC"
                    ).fetchall()
                self._send_json(200, {"rules": [dict(r) for r in rows]})
                return

            if path == "/api/admin/logs":
                if not self._require_admin(user):
                    return
                try:
                    limit = max(1, min(500, int(qs.get("limit", "500") or 500)))
                except ValueError:
                    limit = 500
                self._send_json(
                    200,
                    get_recent_logs(limit=limit, level=qs.get("level", ""), query=qs.get("q", "")),
                )
                return

            if path == "/api/llm-examples":
                if not self._require_admin(user):
                    return
                self._send_json(200, {"examples": list_examples(ctx.db)})
                return

            if path == "/api/email-logs":
                if not self._require_admin(user):
                    return
                q_raw = (qs.get("q") or "").strip()
                status_filter = (qs.get("status") or "").strip()
                method_filter = (qs.get("parse_method") or "").strip()
                user_email_filter = (qs.get("user_email") or "").strip().lower()
                raw_mb_id = (qs.get("mailbox_id") or "").strip()
                try:
                    limit = max(1, min(200, int(qs.get("limit") or 80)))
                except ValueError:
                    limit = 80
                where_parts: list[str] = []
                params: list[Any] = []
                if status_filter:
                    where_parts.append("e.status = ?")
                    params.append(status_filter)
                if method_filter:
                    where_parts.append("e.parse_method = ?")
                    params.append(method_filter)
                if user_email_filter:
                    where_parts.append(
                        "(LOWER(COALESCE(m.imap_user, '')) = ? OR LOWER(COALESCE(u.email, '')) = ?)"
                    )
                    params.extend([user_email_filter, user_email_filter])
                if raw_mb_id:
                    try:
                        where_parts.append("e.mailbox_id = ?")
                        params.append(int(raw_mb_id))
                    except ValueError:
                        pass
                for term in [t for t in q_raw.split() if t][:8]:
                    esc_term = term.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                    pat = f"%{esc_term}%"
                    where_parts.append(
                        "("
                        "LOWER(COALESCE(e.subject, '')) LIKE ? ESCAPE '\\' OR "
                        "LOWER(COALESCE(e.sender, '')) LIKE ? ESCAPE '\\' OR "
                        "LOWER(COALESCE(e.body_preview, '')) LIKE ? ESCAPE '\\' OR "
                        "LOWER(COALESCE(e.raw_body, '')) LIKE ? ESCAPE '\\' OR "
                        "LOWER(COALESCE(e.status, '')) LIKE ? ESCAPE '\\' OR "
                        "LOWER(COALESCE(e.parse_method, '')) LIKE ? ESCAPE '\\' OR "
                        "LOWER(COALESCE(e.parsed_json, '')) LIKE ? ESCAPE '\\' OR "
                        "LOWER(COALESCE(e.detail, '')) LIKE ? ESCAPE '\\' OR "
                        "LOWER(COALESCE(m.label, '')) LIKE ? ESCAPE '\\' OR "
                        "LOWER(COALESCE(m.imap_user, '')) LIKE ? ESCAPE '\\' OR "
                        "LOWER(COALESCE(u.email, '')) LIKE ? ESCAPE '\\' OR "
                        "LOWER(COALESCE(u.display_name, '')) LIKE ? ESCAPE '\\'"
                        ")"
                    )
                    params.extend([pat] * 12)
                where_sql = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""
                with ctx.db.read() as conn:
                    rows = conn.execute(
                        f"""
                        SELECT e.id, e.mailbox_id, m.label AS mailbox_label, m.imap_user AS mailbox_user,
                               u.display_name AS owner_name, u.email AS owner_email,
                               e.sender, e.subject, e.body_preview, e.received_at,
                               e.status, e.parse_method, e.matched_rule_id, e.parsed_json,
                               e.llm_model, e.llm_tokens,
                               e.example_matched_id, e.linked_txn_id, e.linked_bill_id,
                               e.detail, e.created_at
                        FROM email_logs e
                        LEFT JOIN mailboxes m ON m.id = e.mailbox_id
                        LEFT JOIN users u ON u.id = m.owner_user_id
                        {where_sql}
                        ORDER BY e.id DESC
                        LIMIT ?
                        """,
                        (*params, limit),
                    ).fetchall()
                    total_matched = int(
                        conn.execute(
                            f"""
                            SELECT COUNT(*) AS cnt
                            FROM email_logs e
                            LEFT JOIN mailboxes m ON m.id = e.mailbox_id
                            LEFT JOIN users u ON u.id = m.owner_user_id
                            {where_sql}
                            """,
                            tuple(params),
                        ).fetchone()["cnt"]
                    )
                    stats = conn.execute(
                        """
                        SELECT
                            COUNT(*) AS total,
                            COALESCE(SUM(CASE WHEN parse_method = 'llm' THEN 1 ELSE 0 END), 0) AS llm_calls,
                            COALESCE(SUM(CASE WHEN parse_method = 'learned_regex' THEN 1 ELSE 0 END), 0) AS learned_hits,
                            COALESCE(SUM(llm_tokens), 0) AS llm_tokens
                        FROM email_logs
                        """
                    ).fetchone()
                self._send_json(
                    200,
                    {
                        "logs": [dict(r) for r in rows],
                        "stats": dict(stats),
                        "total_matched": total_matched,
                    },
                )
                return

            self._send_error(404, "Not found")

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            max_bytes = 60_000_000 if path == "/api/timeline/import" else 2_000_000
            try:
                body = self._read_json(max_bytes=max_bytes)
            except ValueError as exc:
                self._send_error(400, str(exc))
                return

            # --- Public auth endpoints ---
            if path == "/api/auth/setup":
                with ctx.db.read() as conn:
                    cnt = conn.execute("SELECT COUNT(*) AS cnt FROM users").fetchone()["cnt"]
                if cnt > 0:
                    self._send_error(409, "Setup already completed")
                    return
                username = str(body.get("username") or "").strip().lower()
                password = str(body.get("password") or "")
                display_name = str(body.get("display_name") or username.title()).strip()
                email = str(body.get("email") or "").strip()
                if len(username) < 2 or len(password) < 6:
                    self._send_error(400, "Username (2+ chars) and password (6+ chars) are required")
                    return
                now = utc_now()
                with ctx.db.write() as conn:
                    uid = conn.execute(
                        "INSERT INTO users(username, display_name, email, password_hash, role, created_at) "
                        "VALUES (?, ?, ?, ?, 'admin', ?)",
                        (username, display_name, email, hash_password(password), now),
                    ).lastrowid
                    # Optional partner created during initial setup
                    p_user = str(body.get("partner_username") or "").strip().lower()
                    p_pass = str(body.get("partner_password") or "")
                    if p_user and len(p_pass) >= 6:
                        p_name = str(body.get("partner_display_name") or p_user.title()).strip()
                        p_email = str(body.get("partner_email") or "").strip()
                        conn.execute(
                            "INSERT INTO users(username, display_name, email, password_hash, role, created_at) "
                            "VALUES (?, ?, ?, ?, 'member', ?)",
                            (p_user, p_name, p_email, hash_password(p_pass), now),
                        )
                    # Create a default Joint Household account
                    conn.execute(
                        "INSERT INTO accounts(name, institution, account_type, owner_type, owner_user_id, currency, created_at) "
                        "VALUES ('Joint Household', '', 'bank', 'joint', NULL, ?, ?)",
                        (ctx.settings.default_currency, now),
                    )
                token = create_session_token(int(uid), username, ctx.settings.secret_key, ctx.settings.session_ttl_days)
                self._send_json(
                    201,
                    {"ok": True, "token": token},
                    {"Set-Cookie": self._cookie_header(token, ctx.settings.session_ttl_days * 86400)},
                )
                return

            if path == "/api/auth/login":
                username = str(body.get("username") or "").strip().lower()
                password = str(body.get("password") or "")
                with ctx.db.read() as conn:
                    row = conn.execute(
                        "SELECT * FROM users WHERE username = ?", (username,)
                    ).fetchone()
                if not row or not verify_password(password, row["password_hash"]):
                    self._send_error(401, "Invalid username or password")
                    return
                token = create_session_token(int(row["id"]), row["username"], ctx.settings.secret_key, ctx.settings.session_ttl_days)
                safe_user = {
                    "id": row["id"],
                    "username": row["username"],
                    "display_name": row["display_name"],
                    "email": row["email"],
                    "role": row["role"],
                    "ntfy_topic": row["ntfy_topic"],
                    "telegram_chat_id": row["telegram_chat_id"],
                    "webhook_url": row["webhook_url"],
                    "default_split_mode": row["default_split_mode"],
                }
                self._send_json(
                    200,
                    {"ok": True, "token": token, "user": safe_user},
                    {"Set-Cookie": self._cookie_header(token, ctx.settings.session_ttl_days * 86400)},
                )
                return

            if path == "/api/auth/logout":
                self._send_json(200, {"ok": True}, {"Set-Cookie": self._cookie_header("", 0)})
                return

            if path == "/api/demo/seed":
                res = seed_demo_data(ctx.db, ctx.settings, force=False)
                self._send_json(200, {"ok": True, "seeded": res})
                return

            # --- Authenticated endpoints ---
            user = self._require_user()
            if not user:
                return

            if path == "/api/users":
                if not self._require_admin(user):
                    return
                username = str(body.get("username") or "").strip().lower()
                password = str(body.get("password") or "")
                display_name = str(body.get("display_name") or username.title()).strip()
                email = str(body.get("email") or "").strip()
                if len(username) < 2 or len(password) < 6:
                    self._send_error(400, "Username (2+ chars) and password (6+ chars) required")
                    return
                try:
                    with ctx.db.write() as conn:
                        uid = conn.execute(
                            "INSERT INTO users(username, display_name, email, password_hash, role, created_at) "
                            "VALUES (?, ?, ?, ?, 'member', ?)",
                            (username, display_name, email, hash_password(password), utc_now()),
                        ).lastrowid
                    self._send_json(201, {"ok": True, "id": uid})
                except Exception:
                    self._send_error(409, "Username already exists")
                return

            if path == "/api/settings/llm":
                if not self._require_admin(user):
                    return
                if "openrouter_model" in body:
                    model = str(body.get("openrouter_model") or "").strip()
                    if not model:
                        with ctx.db.write() as conn:
                            conn.execute("DELETE FROM app_settings WHERE key = 'openrouter_model'")
                        effective = ctx.settings.openrouter_model
                    else:
                        ctx.db.set_setting("openrouter_model", model[:120])
                        effective = model[:120]
                else:
                    effective = ctx.db.get_setting("openrouter_model", "").strip() or ctx.settings.openrouter_model
                if body.get("llm_fallback_enabled") is not None:
                    ctx.db.set_setting("llm_fallback_enabled", "1" if body.get("llm_fallback_enabled") else "0")
                if body.get("llm_default_extractor") is not None:
                    ctx.db.set_setting("llm_default_extractor", "1" if body.get("llm_default_extractor") else "0")
                fallback_on = ctx.db.get_setting("llm_fallback_enabled", "1").strip() not in ("0", "false", "no")
                default_on = ctx.db.get_setting("llm_default_extractor", "1").strip() not in ("0", "false", "no")
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "openrouter_model": effective,
                        "is_overridden": bool(ctx.db.get_setting("openrouter_model", "").strip()),
                        "llm_fallback_enabled": fallback_on,
                        "llm_default_extractor": default_on,
                    },
                )
                return

            if path == "/api/profile/notifications":
                if not self._require_admin(user):
                    return
                target_uid_raw = body.get("user_id")
                target_uid = int(target_uid_raw) if str(target_uid_raw or "").isdigit() else int(user["id"])
                ntfy = str(body.get("ntfy_topic") or "").strip()
                tg = str(body.get("telegram_chat_id") or "").strip()
                wh = str(body.get("webhook_url") or "").strip()
                split_mode = str(body.get("default_split_mode") or "joint_covered")
                if split_mode not in ("joint_covered", "split_50_50", "custom"):
                    split_mode = "joint_covered"
                with ctx.db.write() as conn:
                    cur = conn.execute(
                        "UPDATE users SET ntfy_topic = ?, telegram_chat_id = ?, webhook_url = ?, default_split_mode = ? WHERE id = ?",
                        (ntfy, tg, wh, split_mode, target_uid),
                    )
                    if cur.rowcount == 0:
                        self._send_error(404, "User not found")
                        return
                self._send_json(200, {"ok": True, "user_id": target_uid})
                return

            if path == "/api/gamification/checkin":
                res = claim_daily_checkin(ctx.db, user["id"])
                self._send_json(200, {"ok": True, **res})
                return

            if path == "/api/gamification/preferences":
                try:
                    mm = body["motion_mode"] if "motion_mode" in body else None
                    se = body["sound_enabled"] if "sound_enabled" in body else None
                    prefs = update_preferences(ctx.db, user["id"], motion_mode=mm, sound_enabled=se)
                    self._send_json(200, {"ok": True, "preferences": prefs})
                except ValueError as exc:
                    self._send_error(400, str(exc))
                return

            if path == "/api/gamification/challenges":
                cid_raw = body.get("id")
                is_update = (
                    cid_raw is not None
                    and not isinstance(cid_raw, bool)
                    and str(cid_raw).strip() != ""
                )
                try:
                    ch = upsert_home_challenge(ctx.db, user["id"], body)
                    self._send_json(200 if is_update else 201, {"ok": True, "challenge": ch})
                except LookupError as exc:
                    self._send_error(404, str(exc))
                except (TypeError, ValueError) as exc:
                    self._send_error(400, str(exc))
                return

            if path == "/api/accounts":
                name = str(body.get("name") or "").strip()
                if not name:
                    self._send_error(400, "Account name is required")
                    return
                owner_type = "joint" if body.get("owner_type") == "joint" else "personal"
                acct_type = str(body.get("account_type") or "bank")
                if acct_type not in ("bank", "credit_card", "investment", "wallet"):
                    acct_type = "bank"
                owner_user_id = None
                if owner_type == "personal":
                    req_uid = body.get("owner_user_id")
                    owner_user_id = int(req_uid) if str(req_uid or "").isdigit() else user["id"]
                raw_bal = body.get("current_balance")
                cur_bal = None
                if raw_bal not in (None, ""):
                    try:
                        cur_bal = round(float(raw_bal), 2)
                    except (TypeError, ValueError):
                        self._send_error(400, "Invalid current_balance")
                        return
                raw_lim = body.get("credit_limit")
                cred_lim = None
                if raw_lim not in (None, ""):
                    try:
                        cred_lim = round(float(raw_lim), 2)
                    except (TypeError, ValueError):
                        self._send_error(400, "Invalid credit_limit")
                        return
                now = utc_now()
                with ctx.db.write() as conn:
                    aid = conn.execute(
                        "INSERT INTO accounts(name, institution, account_type, owner_type, owner_user_id, identifier, currency, current_balance, credit_limit, balance_updated_at, is_active, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)",
                        (
                            name,
                            str(body.get("institution") or "").strip(),
                            acct_type,
                            owner_type,
                            owner_user_id,
                            str(body.get("identifier") or "").strip(),
                            str(body.get("currency") or ctx.settings.default_currency).upper(),
                            cur_bal,
                            cred_lim,
                            now if cur_bal is not None else None,
                            now,
                        ),
                    ).lastrowid
                self._send_json(201, {"ok": True, "id": aid})
                return

            m_acct_paid = re.fullmatch(r"/api/accounts/(\d+)/mark-paid", path)
            if m_acct_paid:
                aid = int(m_acct_paid.group(1))
                with ctx.db.read() as conn:
                    acct = conn.execute("SELECT * FROM accounts WHERE id = ? AND is_active = 1", (aid,)).fetchone()
                if not acct or (acct["owner_type"] == "personal" and acct["owner_user_id"] != user["id"]):
                    self._send_error(404, "Account not found")
                    return
                paid_date = str(body.get("paid_date") or "").strip()[:10]
                try:
                    amount = round(float(body.get("amount") or 0.0), 2)
                except (TypeError, ValueError):
                    amount = 0.0
                if not paid_date or amount <= 0:
                    self._send_error(400, "paid_date and a positive amount are required")
                    return
                now = utc_now()
                dhash = compute_txn_dedup_hash(aid, paid_date, amount, "debit", "Manual Bill Payment", f"paid-{secrets.token_hex(6)}")
                with ctx.db.write() as conn:
                    tid = conn.execute(
                        "INSERT INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                        "category_type, category, merchant, description, dedup_hash, is_shared, "
                        "split_mode, home_share_pct, source, parse_method, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, 'debit', 'bill_payment', 'Bill Payment', ?, ?, ?, ?, "
                        "'joint_covered', 100.0, 'manual', 'manual', ?, ?)",
                        (
                            aid,
                            acct["owner_user_id"],
                            paid_date,
                            amount,
                            acct["currency"],
                            f"{acct['name']} Payment",
                            "Marked paid manually (no email alert)",
                            dhash,
                            1 if acct["owner_type"] == "joint" else 0,
                            now,
                            now,
                        ),
                    ).lastrowid
                    # Also clear any pending/partial bills tied directly to this card
                    newly_paid_bills = [
                        dict(r)
                        for r in conn.execute(
                            "SELECT id, assigned_to_user_id, due_date FROM bills "
                            "WHERE account_id = ? AND status IN ('pending', 'partial')",
                            (aid,),
                        ).fetchall()
                    ]
                    conn.execute(
                        "UPDATE bills SET paid_amount = total_amount_due, status = 'paid', paid_at = ?, "
                        "silenced_until = NULL, updated_at = ? "
                        "WHERE account_id = ? AND status IN ('pending', 'partial')",
                        (now, now, aid),
                    )
                    # Add payment back to credit card available limit if tracked
                    if acct["account_type"] == "credit_card" and acct["current_balance"] is not None:
                        delta = _compute_balance_delta(acct["account_type"], "debit", "bill_payment", amount)
                        new_bal = round(float(acct["current_balance"]) + delta, 2)
                        new_ts = _advance_balance_updated_at(
                            acct["balance_updated_at"],
                            _date_or_ts_to_utc_iso(paid_date),
                        )
                        conn.execute(
                            "UPDATE accounts SET current_balance = ?, balance_updated_at = ? WHERE id = ?",
                            (new_bal, new_ts, aid),
                        )
                        conn.execute(
                            "UPDATE transactions SET balance_delta = ? WHERE id = ?",
                            (delta, tid),
                        )
                actor_deltas: list[dict[str, Any]] = []
                for b in newly_paid_bills:
                    recipient_uid = int(b["assigned_to_user_id"] or user["id"])
                    gd = safe_record_gamification(
                        ctx.db,
                        recipient_uid,
                        "bill_paid",
                        entity_id=int(b["id"]),
                        bill_due_date=str(b["due_date"] or ""),
                        paid_date=paid_date,
                    )
                    if gd is not None and recipient_uid == int(user["id"]):
                        actor_deltas.append(gd)
                self._send_json(
                    201,
                    {
                        "ok": True,
                        "account_id": aid,
                        "transaction_id": tid,
                        "paid_date": paid_date,
                        "amount": amount,
                        "gamification": _merge_gamification_deltas(actor_deltas),
                    },
                )
                return

            if path == "/api/transactions":
                account_id = int(body.get("account_id") or 0)
                try:
                    amount = round(float(body.get("amount") or 0), 2)
                except (TypeError, ValueError):
                    amount = 0.0
                if account_id <= 0 or amount <= 0:
                    self._send_error(400, "Valid account_id and positive amount required")
                    return
                with ctx.db.read() as conn:
                    acct = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
                if not acct or (acct["owner_type"] == "personal" and acct["owner_user_id"] != user["id"]):
                    self._send_error(404, "Account not found")
                    return
                txn_date = str(body.get("txn_date") or date.today().isoformat()).strip()[:10]
                raw_time = str(body.get("txn_time") or "").strip()
                m_time = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)(?::[0-5]\d)?", raw_time)
                txn_time = f"{int(m_time.group(1)):02d}:{int(m_time.group(2)):02d}" if m_time else ""
                txn_ts = ""
                if txn_date and txn_time:
                    try:
                        local_dt = datetime.fromisoformat(f"{txn_date}T{txn_time}:00").replace(tzinfo=get_local_tz())
                        txn_ts = local_dt.astimezone(timezone.utc).isoformat(timespec="seconds")
                    except ValueError:
                        txn_ts = ""
                cat_type = str(body.get("category_type") or "expense").strip().lower()
                if cat_type not in VALID_TXN_TYPES:
                    cat_type = "expense"
                default_dir, default_cat = TXN_TYPE_DEFAULTS[cat_type]
                raw_dir = str(body.get("direction") or "").strip().lower()
                direction = raw_dir if raw_dir in ("debit", "credit") else (default_dir or "debit")
                category = str(body.get("category") or default_cat).strip() or default_cat
                merchant = str(body.get("merchant") or "Manual Entry").strip()
                desc = str(body.get("description") or "").strip()
                ref = str(body.get("reference_id") or "").strip()
                is_shared = 1 if acct["owner_type"] == "joint" else (1 if body.get("is_shared") else 0)
                split_mode = str(body.get("split_mode") or user.get("default_split_mode") or "joint_covered")
                if split_mode not in ("joint_covered", "split_50_50", "custom"):
                    split_mode = "joint_covered"
                home_share_pct = float(body.get("home_share_pct") or 100.0)
                home_share_pct = max(0.0, min(100.0, home_share_pct))

                now = utc_now()
                dedup_hash = compute_txn_dedup_hash(account_id, txn_date, amount, direction, merchant, ref or f"man-{secrets.token_hex(6)}")
                with ctx.db.write() as conn:
                    tid = conn.execute(
                        "INSERT INTO transactions(account_id, owner_user_id, txn_date, txn_time, txn_ts, amount, currency, direction, "
                        "category_type, category, merchant, description, reference_id, dedup_hash, is_shared, "
                        "shared_by_user_id, shared_at, split_mode, home_share_pct, source, parse_method, balance_delta, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'manual', 'manual', ?, ?, ?)",
                        (
                            account_id,
                            acct["owner_user_id"],
                            txn_date,
                            txn_time,
                            txn_ts,
                            amount,
                            acct["currency"],
                            direction,
                            cat_type,
                            category,
                            merchant,
                            desc,
                            ref,
                            dedup_hash,
                            is_shared,
                            user["id"] if is_shared and acct["owner_type"] == "personal" else None,
                            now if is_shared else None,
                            split_mode,
                            home_share_pct,
                            None,
                            now,
                            now,
                        ),
                    ).lastrowid
                    if acct["current_balance"] is not None:
                        delta = _compute_balance_delta(acct["account_type"], direction, cat_type, amount)
                        if abs(delta) > 0.001:
                            new_bal = round(float(acct["current_balance"]) + delta, 2)
                            cand_ts = _date_or_ts_to_utc_iso(txn_date, txn_time, txn_ts)
                            new_ts = _advance_balance_updated_at(acct["balance_updated_at"], cand_ts)
                            conn.execute(
                                "UPDATE accounts SET current_balance = ?, balance_updated_at = ? WHERE id = ?",
                                (new_bal, new_ts, account_id),
                            )
                            conn.execute(
                                "UPDATE transactions SET balance_delta = ? WHERE id = ?",
                                (delta, tid),
                            )
                matched = match_transaction_to_bills(ctx.db, int(tid), ctx.settings)
                transfer_hit = apply_counterparty_transfer_check(ctx.db, int(tid))
                transfer_pairs = reconcile_internal_transfers(db=ctx.db)
                if body.get("tags") is not None:
                    with ctx.db.write() as conn:
                        conn.execute(
                            "UPDATE transactions SET tags = ? WHERE id = ?",
                            (normalize_tags(body.get("tags")), tid),
                        )
                else:
                    apply_merchant_rules_to_txn(ctx.db, int(tid))
                budget_alerts = check_budget_alerts(ctx.db, ctx.settings, month=txn_date[:7])
                self._send_json(
                    201,
                    {
                        "ok": True,
                        "id": tid,
                        "matched_bills": matched,
                        "marked_transfer": bool(transfer_hit),
                        "transfer_pairs": transfer_pairs,
                        "budget_alerts_sent": len(budget_alerts),
                    },
                )
                return

            if path == "/api/timeline/import":
                payload = body.get("data") if isinstance(body.get("data"), dict) else body
                try:
                    win = max(5, min(240, int(body.get("window_minutes") or DEFAULT_WINDOW_MINUTES)))
                except (TypeError, ValueError):
                    win = DEFAULT_WINDOW_MINUTES
                use_cutoff = bool(body.get("use_start_date_cutoff", True))
                cutoff = ctx.settings.email_start_date if use_cutoff else ""
                res = import_timeline_data(
                    ctx.db,
                    user["id"],
                    payload,
                    correlate=bool(body.get("correlate", True)),
                    window_minutes=win,
                    start_date_cutoff=cutoff,
                )
                self._send_json(200, res)
                return

            if path == "/api/timeline/correlate":
                try:
                    win = max(5, min(240, int(body.get("window_minutes") or DEFAULT_WINDOW_MINUTES)))
                except (TypeError, ValueError):
                    win = DEFAULT_WINDOW_MINUTES
                res = correlate_user_transactions(
                    ctx.db,
                    user["id"],
                    window_minutes=win,
                    overwrite=bool(body.get("overwrite", True)),
                )
                self._send_json(200, {"ok": True, **res})
                return

            if path == "/api/timeline/places":
                label = str(body.get("label") or "").strip()
                try:
                    lat = float(body.get("lat"))
                    lng = float(body.get("lng"))
                    radius_m = float(body.get("radius_m") or DEFAULT_RADIUS_METERS)
                except (TypeError, ValueError):
                    self._send_error(400, "Valid label, lat, and lng are required")
                    return
                if not label or not (-90.0 <= lat <= 90.0) or not (-180.0 <= lng <= 180.0):
                    self._send_error(400, "Valid label, lat, and lng are required")
                    return
                res = upsert_saved_place(
                    ctx.db,
                    user["id"],
                    label=label,
                    lat=lat,
                    lng=lng,
                    radius_m=radius_m,
                    place_id=str(body.get("place_id") or ""),
                )
                self._send_json(201, {"ok": True, "place": res})
                return

            m_split_settle = re.fullmatch(r"/api/transactions/(\d+)/split/settle", path)
            if m_split_settle:
                tid = int(m_split_settle.group(1))
                want_settled = bool(body.get("is_settled", True))
                with ctx.db.read() as conn:
                    prev_split = conn.execute(
                        "SELECT id, is_settled FROM splits WHERE transaction_id = ?",
                        (tid,),
                    ).fetchone()
                try:
                    res = set_split_settled(ctx.db, tid, user["id"], want_settled)
                except LookupError as exc:
                    self._send_error(404, str(exc))
                    return
                gam_delta = None
                if want_settled and prev_split is not None and int(prev_split["is_settled"] or 0) == 0:
                    gam_delta = safe_record_gamification(
                        ctx.db,
                        user["id"],
                        "split_settled",
                        entity_id=int(prev_split["id"]),
                    )
                self._send_json(200, {"ok": True, **res, "gamification": gam_delta})
                return

            m_split_post = re.fullmatch(r"/api/transactions/(\d+)/split", path)
            if m_split_post:
                tid = int(m_split_post.group(1))
                split_type = str(body.get("split_type") or "equal_50_50").strip()
                participants = body.get("participants")
                if not isinstance(participants, list):
                    self._send_error(400, "participants array is required")
                    return
                payer_raw = body.get("paid_by_user_id")
                paid_by_uid = int(payer_raw) if str(payer_raw or "").isdigit() else None
                try:
                    res = upsert_transaction_split(
                        ctx.db,
                        tid,
                        user["id"],
                        split_type=split_type,
                        participants=participants,
                        paid_by_user_id=paid_by_uid,
                        note=str(body.get("note") or ""),
                    )
                    self._send_json(200, {"ok": True, "split": res})
                except LookupError as exc:
                    self._send_error(404, str(exc))
                except ValueError as exc:
                    self._send_error(400, str(exc))
                return

            m_note_post = re.fullmatch(r"/api/transactions/(\d+)/note", path)
            if m_note_post:
                tid = int(m_note_post.group(1))
                with ctx.db.read() as conn:
                    row = conn.execute(
                        "SELECT t.id, t.owner_user_id, a.owner_type AS acct_owner_type "
                        "FROM transactions t JOIN accounts a ON a.id = t.account_id WHERE t.id = ?",
                        (tid,),
                    ).fetchone()
                if not row or (row["acct_owner_type"] == "personal" and row["owner_user_id"] != user["id"]):
                    self._send_error(404, "Transaction not found")
                    return
                note_txt = str(body.get("note") or "").strip()[:500]
                with ctx.db.write() as conn:
                    conn.execute(
                        "UPDATE transactions SET notes = ?, updated_at = ? WHERE id = ?",
                        (note_txt, utc_now(), tid),
                    )
                self._send_json(200, {"ok": True, "id": tid, "notes": note_txt})
                return

            if path == "/api/merchant-rules":
                try:
                    raw_sh = body.get("is_shared")
                    is_sh = None if raw_sh in (None, "") else bool(raw_sh)
                    res = upsert_merchant_rule(
                        ctx.db,
                        user["id"],
                        pattern=str(body.get("pattern") or ""),
                        category=str(body.get("category") or ""),
                        category_type=str(body.get("category_type") or ""),
                        is_shared=is_sh,
                        shared_scope=bool(body.get("shared_scope", False)) and (user.get("role") == "admin"),
                        apply_existing=bool(body.get("apply_existing", False)),
                    )
                    self._send_json(201, {"ok": True, "rule": res})
                except ValueError as exc:
                    self._send_error(400, str(exc))
                return

            if path == "/api/budgets":
                try:
                    raw_cats = body.get("categories")
                    cat_list = [str(x) for x in raw_cats] if isinstance(raw_cats, list) else None
                    raw_bid = body.get("id")
                    bid = int(raw_bid) if raw_bid not in (None, "") else None
                    res = upsert_budget(
                        ctx.db,
                        user["id"],
                        scope=str(body.get("scope") or "home"),
                        category=str(body.get("category") or ""),
                        monthly_limit=float(body.get("monthly_limit") or 0),
                        currency=str(body.get("currency") or ctx.settings.default_currency),
                        categories=cat_list,
                        budget_id=bid,
                    )
                    budget_alerts = check_budget_alerts(ctx.db, ctx.settings)
                    self._send_json(201, {"ok": True, "budget": res, "budget_alerts_sent": len(budget_alerts)})
                except LookupError as exc:
                    self._send_error(404, str(exc))
                except (TypeError, ValueError) as exc:
                    self._send_error(400, str(exc))
                return

            if path == "/api/account-snapshots":
                try:
                    res = upsert_account_snapshot(
                        ctx.db,
                        user["id"],
                        account_id=int(body.get("account_id") or 0),
                        month=str(body.get("month") or date.today().isoformat()[:7]),
                        balance=float(body.get("balance")),
                    )
                    gam_delta = safe_record_gamification(
                        ctx.db,
                        user["id"],
                        "snapshot",
                        entity_id=int(res["account_id"]),
                    )
                    self._send_json(201, {"ok": True, "snapshot": res, "gamification": gam_delta})
                except LookupError as exc:
                    self._send_error(404, str(exc))
                except (TypeError, ValueError) as exc:
                    self._send_error(400, str(exc))
                return

            if path == "/api/fx-rates":
                if not self._require_admin(user):
                    return
                try:
                    res = upsert_fx_rate(
                        ctx.db,
                        currency=str(body.get("currency") or ""),
                        rate_to_base=float(body.get("rate_to_base") or 0),
                    )
                    self._send_json(200, {"ok": True, "rate": res})
                except (TypeError, ValueError) as exc:
                    self._send_error(400, str(exc))
                return

            if path == "/api/fx-rates/refresh":
                if not self._require_admin(user):
                    return
                res = refresh_fx_rates(ctx.db, ctx.settings.default_currency)
                if res.get("ok"):
                    res["gamification"] = safe_record_gamification(ctx.db, user["id"], "market_sync")
                self._send_json(200 if res.get("ok") else 502, res)
                return

            if path == "/api/indmoney/sync":
                try:
                    res = sync_indmoney_portfolio(
                        ctx.db,
                        user["id"],
                        access_token=str(body.get("access_token") or ""),
                        include_in=bool(body.get("include_in", True)),
                        include_us=bool(body.get("include_us", True)),
                        base_currency=ctx.settings.default_currency,
                    )
                    self._send_json(200 if res.get("ok") else 502, res)
                except ValueError as exc:
                    self._send_error(400, str(exc))
                return

            if path == "/api/indmoney/import-text":
                try:
                    res = extract_and_save_portfolio_text(
                        ctx.db,
                        user["id"],
                        raw_text=str(body.get("text") or ""),
                        settings=ctx.settings,
                        source=str(body.get("source") or "mutual_funds"),
                        base_currency=ctx.settings.default_currency,
                    )
                    self._send_json(200, res)
                except ValueError as exc:
                    self._send_error(400, str(exc))
                except Exception as exc:
                    self._send_error(502, str(exc))
                return

            if path == "/api/indmoney/refresh-prices":
                res = refresh_user_market_prices(ctx.db, user["id"], ctx.settings.default_currency)
                if isinstance(res, dict):
                    res["gamification"] = safe_record_gamification(ctx.db, user["id"], "market_sync")
                self._send_json(200, res)
                return

            if path == "/api/deposits":
                try:
                    item = create_deposit(ctx.db, user["id"], body, default_currency=ctx.settings.default_currency)
                    self._send_json(201, {"ok": True, "deposit": item})
                except ValueError as exc:
                    self._send_error(400, str(exc))
                return

            if path == "/api/statement/preview":
                try:
                    res = preview_statement_import(
                        ctx.db,
                        user["id"],
                        account_id=int(body.get("account_id") or 0),
                        csv_text=str(body.get("csv_text") or ""),
                    )
                    self._send_json(200, {"ok": True, **res})
                except LookupError as exc:
                    self._send_error(404, str(exc))
                except (TypeError, ValueError) as exc:
                    self._send_error(400, str(exc))
                return

            if path == "/api/statement/commit":
                rows_in = body.get("rows")
                if not isinstance(rows_in, list):
                    self._send_error(400, "rows list is required")
                    return
                try:
                    res = commit_statement_import(
                        ctx.db,
                        user["id"],
                        account_id=int(body.get("account_id") or 0),
                        rows=rows_in,
                    )
                    check_budget_alerts(ctx.db, ctx.settings)
                    self._send_json(200, res)
                except LookupError as exc:
                    self._send_error(404, str(exc))
                except (TypeError, ValueError) as exc:
                    self._send_error(400, str(exc))
                return

            if path == "/api/transactions/reconcile-transfers":
                pairs = reconcile_internal_transfers(
                    ctx.db,
                    max_days=max(0, min(7, int(body.get("max_days", 2)))),
                )
                self._send_json(200, {"ok": True, "pairs_found": len(pairs), "pairs": pairs})
                return

            m_ctype = re.fullmatch(r"/api/transactions/(\d+)/category-type", path)
            if m_ctype:
                tid = int(m_ctype.group(1))
                new_type = str(body.get("category_type") or "").strip().lower()
                if new_type not in VALID_TXN_TYPES:
                    self._send_error(400, "Invalid category_type")
                    return
                with ctx.db.read() as conn:
                    row = conn.execute(
                        "SELECT t.*, a.owner_type AS acct_owner_type FROM transactions t JOIN accounts a ON a.id = t.account_id WHERE t.id = ?",
                        (tid,),
                    ).fetchone()
                if not row or (row["acct_owner_type"] == "personal" and row["owner_user_id"] != user["id"]):
                    self._send_error(404, "Transaction not found")
                    return
                default_dir, default_cat = TXN_TYPE_DEFAULTS[new_type]
                raw_dir = str(body.get("direction") or "").strip().lower()
                new_dir = raw_dir if raw_dir in ("debit", "credit") else (default_dir or str(row["direction"] or "debit"))
                raw_cat = str(body.get("category") or "").strip()
                new_cat = raw_cat if raw_cat else default_cat
                now = utc_now()
                with ctx.db.write() as conn:
                    if new_type == "settlement":
                        # Determine recipient user (explicit, paired leg's owner, or the other household user)
                        to_uid = body.get("settlement_to_user_id")
                        pair_row = None
                        if row["transfer_pair_id"]:
                            pair_row = conn.execute(
                                "SELECT id, account_id, owner_user_id, direction, amount, available_balance, balance_delta "
                                "FROM transactions WHERE id = ?",
                                (int(row["transfer_pair_id"]),),
                            ).fetchone()
                        if not to_uid and pair_row and pair_row["owner_user_id"] and pair_row["owner_user_id"] != row["owner_user_id"]:
                            to_uid = int(pair_row["owner_user_id"])
                        if not to_uid:
                            other_u = conn.execute(
                                "SELECT id FROM users WHERE id != ? ORDER BY id ASC LIMIT 1",
                                (user["id"],),
                            ).fetchone()
                            to_uid = int(other_u["id"]) if other_u else None
                        to_uid_val = int(to_uid) if str(to_uid or "").isdigit() else None
                        new_delta = _reconcile_txn_balance_change(
                            conn,
                            int(row["account_id"]),
                            old_balance_delta=row["balance_delta"],
                            available_balance=row["available_balance"],
                            new_direction=new_dir,
                            new_category_type="settlement",
                            new_amount=float(row["amount"]),
                            new_transfer_kind="settlement",
                            txn_ts=str(row["txn_ts"] or ""),
                            txn_date=str(row["txn_date"] or ""),
                            txn_time=str(row["txn_time"] or ""),
                            allow_initial_apply=(new_dir != str(row["direction"] or "") or "settlement" != str(row["category_type"] or "")),
                        )
                        conn.execute(
                            "UPDATE transactions SET direction = ?, category_type = 'settlement', category = ?, "
                            "transfer_kind = 'settlement', settlement_to_user_id = ?, is_shared = 0, balance_delta = ?, updated_at = ? WHERE id = ?",
                            (new_dir, new_cat, to_uid_val, new_delta, now, tid),
                        )
                        # Sync paired leg as settlement too (privacy-safe: only updates category_type/settlement_to_user_id)
                        if pair_row:
                            pair_delta = _reconcile_txn_balance_change(
                                conn,
                                int(pair_row["account_id"]),
                                old_balance_delta=pair_row["balance_delta"],
                                available_balance=pair_row["available_balance"],
                                new_direction=str(pair_row["direction"] or "debit"),
                                new_category_type="settlement",
                                new_amount=float(pair_row["amount"]),
                                new_transfer_kind="settlement",
                                allow_initial_apply=False,
                            )
                            conn.execute(
                                "UPDATE transactions SET category_type = 'settlement', category = 'Settlement', "
                                "transfer_kind = 'settlement', settlement_to_user_id = ?, balance_delta = ?, updated_at = ? WHERE id = ?",
                                (to_uid_val, pair_delta, now, int(pair_row["id"])),
                            )
                        self._send_json(
                            200,
                            {
                                "ok": True,
                                "id": tid,
                                "direction": new_dir,
                                "category_type": "settlement",
                                "category": new_cat,
                                "settlement_to_user_id": to_uid_val,
                            },
                        )
                        return
                    if new_type == "borrowed":
                        new_delta = _reconcile_txn_balance_change(
                            conn,
                            int(row["account_id"]),
                            old_balance_delta=row["balance_delta"],
                            available_balance=row["available_balance"],
                            new_direction=new_dir,
                            new_category_type="borrowed",
                            new_amount=float(row["amount"]),
                            new_transfer_kind="borrowed",
                            txn_ts=str(row["txn_ts"] or ""),
                            txn_date=str(row["txn_date"] or ""),
                            txn_time=str(row["txn_time"] or ""),
                            allow_initial_apply=(new_dir != str(row["direction"] or "") or "borrowed" != str(row["category_type"] or "")),
                        )
                        conn.execute(
                            "UPDATE transactions SET direction = ?, category_type = 'borrowed', category = ?, "
                            "transfer_kind = 'borrowed', is_shared = 0, settlement_to_user_id = NULL, balance_delta = ?, updated_at = ? WHERE id = ?",
                            (new_dir, new_cat, new_delta, now, tid),
                        )
                        if row["transfer_pair_id"]:
                            pair_b = conn.execute(
                                "SELECT id, account_id, direction, amount, available_balance, balance_delta "
                                "FROM transactions WHERE id = ?",
                                (int(row["transfer_pair_id"]),),
                            ).fetchone()
                            if pair_b:
                                pair_delta = _reconcile_txn_balance_change(
                                    conn,
                                    int(pair_b["account_id"]),
                                    old_balance_delta=pair_b["balance_delta"],
                                    available_balance=pair_b["available_balance"],
                                    new_direction=str(pair_b["direction"] or "debit"),
                                    new_category_type="borrowed",
                                    new_amount=float(pair_b["amount"]),
                                    new_transfer_kind="borrowed",
                                    allow_initial_apply=False,
                                )
                                conn.execute(
                                    "UPDATE transactions SET category_type = 'borrowed', category = 'Borrowed', "
                                    "transfer_kind = 'borrowed', settlement_to_user_id = NULL, balance_delta = ?, updated_at = ? WHERE id = ?",
                                    (pair_delta, now, int(pair_b["id"])),
                                )
                        self._send_json(200, {"ok": True, "id": tid, "direction": new_dir, "category_type": "borrowed", "category": new_cat})
                        return
                    new_tkind = str(row["transfer_kind"] or "") if new_type == "self_transfer" else ""
                    new_delta = _reconcile_txn_balance_change(
                        conn,
                        int(row["account_id"]),
                        old_balance_delta=row["balance_delta"],
                        available_balance=row["available_balance"],
                        new_direction=new_dir,
                        new_category_type=new_type,
                        new_amount=float(row["amount"]),
                        new_transfer_kind=new_tkind,
                        txn_ts=str(row["txn_ts"] or ""),
                        txn_date=str(row["txn_date"] or ""),
                        txn_time=str(row["txn_time"] or ""),
                        allow_initial_apply=(new_dir != str(row["direction"] or "") or new_type != str(row["category_type"] or "")),
                    )
                    conn.execute(
                        "UPDATE transactions SET direction = ?, category_type = ?, category = ?, "
                        "transfer_pair_id = CASE WHEN ? = 'self_transfer' THEN transfer_pair_id ELSE NULL END, "
                        "transfer_kind = CASE WHEN ? = 'self_transfer' THEN transfer_kind ELSE '' END, "
                        "settlement_to_user_id = NULL, balance_delta = ?, updated_at = ? WHERE id = ?",
                        (new_dir, new_type, new_cat, new_type, new_type, new_delta, now, tid),
                    )
                self._send_json(200, {"ok": True, "id": tid, "direction": new_dir, "category_type": new_type, "category": new_cat})
                return

            # Toggle visibility (#5): private personal expense <-> Home Expense
            m_share = re.fullmatch(r"/api/transactions/(\d+)/share", path)
            if m_share:
                tid = int(m_share.group(1))
                with ctx.db.read() as conn:
                    row = conn.execute(
                        """
                        SELECT t.*, a.owner_type AS acct_owner_type
                        FROM transactions t JOIN accounts a ON a.id = t.account_id
                        WHERE t.id = ?
                        """,
                        (tid,),
                    ).fetchone()
                if not row:
                    self._send_error(404, "Transaction not found")
                    return
                if row["acct_owner_type"] == "joint":
                    self._send_error(400, "Joint account transactions are always shared by default")
                    return
                if row["owner_user_id"] != user["id"]:
                    self._send_error(404, "Transaction not found")
                    return
                new_shared = 1 if body.get("is_shared", not bool(row["is_shared"])) else 0
                split_mode = str(body.get("split_mode") or row["split_mode"] or "joint_covered")
                if split_mode not in ("joint_covered", "split_50_50", "custom"):
                    split_mode = "joint_covered"
                txn_amt = float(row["amount"])
                raw_exact = body.get("home_share_amount")
                exact_amt: float | None = None
                if not new_shared:
                    pct = 100.0
                    exact_amt = None
                elif raw_exact not in (None, ""):
                    exact_amt = round(max(0.0, min(txn_amt, float(raw_exact))), 2)
                    pct = round((exact_amt / txn_amt) * 100.0, 2) if txn_amt > 0 else 0.0
                    split_mode = "custom"
                elif split_mode == "split_50_50":
                    exact_amt = round(txn_amt / 2.0, 2)
                    pct = 50.0
                elif split_mode == "joint_covered":
                    exact_amt = None
                    pct = 100.0
                else:
                    pct = float(body.get("home_share_pct", row["home_share_pct"] if row["home_share_pct"] else 100.0))
                    pct = max(0.0, min(100.0, pct))
                now = utc_now()
                with ctx.db.write() as conn:
                    conn.execute(
                        "UPDATE transactions SET is_shared = ?, shared_by_user_id = ?, shared_at = ?, "
                        "split_mode = ?, home_share_pct = ?, home_share_amount = ?, updated_at = ? WHERE id = ?",
                        (new_shared, user["id"] if new_shared else None, now if new_shared else None, split_mode, pct, exact_amt, now, tid),
                    )
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "id": tid,
                        "is_shared": bool(new_shared),
                        "split_mode": split_mode,
                        "home_share_pct": pct,
                        "home_share_amount": exact_amt,
                    },
                )
                return

            if path == "/api/stories":
                title = str(body.get("title") or "").strip()
                if not title:
                    self._send_error(400, "Story title is required")
                    return
                now = utc_now()
                with ctx.db.write() as conn:
                    sid = conn.execute(
                        "INSERT INTO stories(title, notes, owner_user_id, is_shared, status, exclude_from_totals, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, 'open', ?, ?, ?)",
                        (
                            title[:120],
                            str(body.get("notes") or "").strip()[:500],
                            user["id"],
                            1 if body.get("is_shared", False) else 0,
                            1 if body.get("exclude_from_totals", False) else 0,
                            now,
                            now,
                        ),
                    ).lastrowid
                self._send_json(201, {"ok": True, "id": sid})
                return

            m_story_add = re.fullmatch(r"/api/stories/(\d+)/transactions", path)
            if m_story_add:
                sid = int(m_story_add.group(1))
                tid = int(body.get("transaction_id") or 0)
                if tid <= 0:
                    self._send_error(400, "transaction_id is required")
                    return
                with ctx.db.read() as conn:
                    story = conn.execute("SELECT * FROM stories WHERE id = ?", (sid,)).fetchone()
                    txn = conn.execute(
                        "SELECT t.*, a.owner_type AS acct_owner_type FROM transactions t JOIN accounts a ON a.id = t.account_id WHERE t.id = ?",
                        (tid,),
                    ).fetchone()
                if not story or (not story["is_shared"] and story["owner_user_id"] != user["id"]):
                    self._send_error(404, "Story not found")
                    return
                if not txn or (txn["acct_owner_type"] == "personal" and not txn["is_shared"] and txn["owner_user_id"] != user["id"]):
                    self._send_error(404, "Transaction not found")
                    return
                note = str(body.get("note") or "").strip()[:200]
                now = utc_now()
                with ctx.db.write() as conn:
                    conn.execute(
                        "INSERT INTO story_transactions(story_id, transaction_id, note, created_at) VALUES (?, ?, ?, ?) "
                        "ON CONFLICT(story_id, transaction_id) DO UPDATE SET note = excluded.note",
                        (sid, tid, note, now),
                    )
                    conn.execute("UPDATE stories SET updated_at = ? WHERE id = ?", (now, sid))
                self._send_json(201, {"ok": True, "story_id": sid, "transaction_id": tid})
                return

            if path == "/api/bills":
                biller = str(body.get("biller_name") or "").strip()
                try:
                    total_due = round(float(body.get("total_amount_due") or 0), 2)
                except (TypeError, ValueError):
                    total_due = 0.0
                due_date = str(body.get("due_date") or "").strip()
                if not biller or total_due <= 0 or not due_date:
                    self._send_error(400, "biller_name, total_amount_due (>0), and due_date required")
                    return
                min_due = body.get("minimum_amount_due")
                min_due_val = round(float(min_due), 2) if min_due not in (None, "", 0, "0") else None
                is_shared = 1 if body.get("is_shared", True) else 0
                assigned_id = int(body.get("assigned_to_user_id") or user["id"])
                acct_id = int(body["account_id"]) if body.get("account_id") else None
                if acct_id:
                    with ctx.db.read() as conn:
                        acct = conn.execute("SELECT * FROM accounts WHERE id = ?", (acct_id,)).fetchone()
                        if not acct or (acct["owner_type"] == "personal" and acct["owner_user_id"] != user["id"]):
                            acct_id = None
                now = utc_now()
                autopay_date = str(body.get("autopay_date") or "").strip()[:10]
                if autopay_date and not re.match(r"^\d{4}-\d{2}-\d{2}$", autopay_date):
                    self._send_error(400, "autopay_date must be YYYY-MM-DD")
                    return
                dhash = compute_bill_dedup_hash(biller, str(body.get("account_identifier") or ""), due_date, total_due)
                with ctx.db.write() as conn:
                    bid = conn.execute(
                        "INSERT INTO bills(account_id, biller_name, bill_type, account_identifier, statement_key, "
                        "total_amount_due, minimum_amount_due, paid_amount, currency, due_date, autopay_date, assigned_to_user_id, "
                        "is_shared, status, source, parse_method, dedup_hash, notes, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, 0.0, ?, ?, ?, ?, ?, 'pending', 'manual', 'manual', ?, ?, ?, ?)",
                        (
                            acct_id,
                            biller,
                            str(body.get("bill_type") or "credit_card"),
                            str(body.get("account_identifier") or "").strip(),
                            due_date[:7],
                            total_due,
                            min_due_val,
                            str(body.get("currency") or ctx.settings.default_currency).upper(),
                            due_date,
                            autopay_date,
                            assigned_id,
                            is_shared,
                            dhash,
                            str(body.get("notes") or "").strip(),
                            now,
                            now,
                        ),
                    ).lastrowid
                matched = match_all_pending_bills(ctx.db, ctx.settings)
                self._send_json(201, {"ok": True, "id": bid, "matched": matched})
                return

            if path == "/api/bills/match-payments":
                matched = match_all_pending_bills(ctx.db, ctx.settings)
                self._send_json(200, {"ok": True, "matched": matched})
                return

            m_alias = re.fullmatch(r"/api/card-aliases/(\d+)/link", path)
            if m_alias:
                aid = int(m_alias.group(1))
                with ctx.db.read() as conn:
                    alias = conn.execute("SELECT * FROM card_aliases WHERE id = ?", (aid,)).fetchone()
                if not alias or (not alias["is_shared"] and alias["owner_user_id"] != user["id"]):
                    self._send_error(404, "Card alias not found")
                    return
                raw_acct_id = body.get("account_id")
                target_acct_id = int(raw_acct_id) if raw_acct_id not in (None, "", 0, "0") else None
                if target_acct_id is not None:
                    with ctx.db.read() as conn:
                        acct = conn.execute("SELECT * FROM accounts WHERE id = ? AND is_active = 1", (target_acct_id,)).fetchone()
                    if not acct or (acct["owner_type"] == "personal" and acct["owner_user_id"] != user["id"]):
                        self._send_error(404, "Account not found")
                        return
                with ctx.db.write() as conn:
                    conn.execute("UPDATE card_aliases SET account_id = ? WHERE id = ?", (target_acct_id, aid))
                    reassigned_bills = 0
                    if target_acct_id is not None and body.get("reassign_existing", True):
                        cur = conn.execute(
                            "UPDATE bills SET account_id = ?, updated_at = ? "
                            "WHERE LOWER(account_identifier) = ? AND (is_shared = 1 OR assigned_to_user_id = ?)",
                            (target_acct_id, utc_now(), str(alias["identifier"]).lower(), user["id"]),
                        )
                        reassigned_bills = int(cur.rowcount or 0)
                self._send_json(200, {"ok": True, "id": aid, "account_id": target_acct_id, "reassigned_bills": reassigned_bills})
                return

            m_bill_action = re.fullmatch(r"/api/bills/(\d+)/(silence|unsilence|mark-paid|assign|autopay)", path)
            if m_bill_action:
                bid = int(m_bill_action.group(1))
                action = m_bill_action.group(2)
                with ctx.db.read() as conn:
                    bill = conn.execute("SELECT * FROM bills WHERE id = ?", (bid,)).fetchone()
                if not bill or (not bill["is_shared"] and bill["assigned_to_user_id"] != user["id"]):
                    self._send_error(404, "Bill not found")
                    return
                now = utc_now()
                if action == "silence":
                    mode = str(body.get("mode") or "forever")  # forever | 1d | 3d | 7d | date
                    reason = str(body.get("reason") or "Silenced by user").strip()
                    if mode == "forever":
                        sil_until = "forever"
                    elif mode == "1d":
                        sil_until = (date.today() + timedelta(days=1)).isoformat()
                    elif mode == "3d":
                        sil_until = (date.today() + timedelta(days=3)).isoformat()
                    elif mode == "7d":
                        sil_until = (date.today() + timedelta(days=7)).isoformat()
                    else:
                        sil_until = str(body.get("until") or "forever")
                    with ctx.db.write() as conn:
                        conn.execute(
                            "UPDATE bills SET silenced_until = ?, silenced_reason = ?, updated_at = ? WHERE id = ?",
                            (sil_until, reason, now, bid),
                        )
                    self._send_json(200, {"ok": True, "id": bid, "silenced_until": sil_until})
                    return

                if action == "unsilence":
                    with ctx.db.write() as conn:
                        conn.execute(
                            "UPDATE bills SET silenced_until = NULL, silenced_reason = '', updated_at = ? WHERE id = ?",
                            (now, bid),
                        )
                    self._send_json(200, {"ok": True, "id": bid})
                    return

                if action == "mark-paid":
                    prev_status = bill["status"]
                    paid_date = local_today().isoformat()
                    amt = body.get("amount")
                    total_due = float(bill["total_amount_due"])
                    pay_amt = float(amt) if amt is not None else max(0.0, total_due - float(bill["paid_amount"]))
                    if pay_amt <= 0:
                        pay_amt = total_due
                    with ctx.db.write() as conn:
                        conn.execute(
                            "INSERT INTO bill_payments(bill_id, transaction_id, amount, paid_date, note, created_at) "
                            "VALUES (?, NULL, ?, ?, ?, ?)",
                            (bid, round(pay_amt, 2), paid_date, str(body.get("note") or "Marked paid manually"), now),
                        )
                        new_paid = float(
                            conn.execute("SELECT COALESCE(SUM(amount), 0) AS s FROM bill_payments WHERE bill_id = ?", (bid,)).fetchone()["s"]
                        )
                        status = "paid" if new_paid >= total_due - 1.0 else "partial"
                        conn.execute(
                            "UPDATE bills SET paid_amount = ?, status = ?, paid_at = ?, silenced_until = NULL, updated_at = ? WHERE id = ?",
                            (round(new_paid, 2), status, now if status == "paid" else None, now, bid),
                        )
                    gam_delta = None
                    if prev_status != "paid" and status == "paid":
                        recipient_uid = int(bill["assigned_to_user_id"] or user["id"])
                        gd = safe_record_gamification(
                            ctx.db,
                            recipient_uid,
                            "bill_paid",
                            entity_id=bid,
                            bill_due_date=str(bill["due_date"] or ""),
                            paid_date=paid_date,
                        )
                        if recipient_uid == int(user["id"]):
                            gam_delta = gd
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "id": bid,
                            "status": status,
                            "paid_amount": round(new_paid, 2),
                            "gamification": gam_delta,
                        },
                    )
                    return

                if action == "autopay":
                    ap_date = str(body.get("autopay_date") or "").strip()[:10]
                    if ap_date and not re.match(r"^\d{4}-\d{2}-\d{2}$", ap_date):
                        self._send_error(400, "autopay_date must be YYYY-MM-DD or empty")
                        return
                    with ctx.db.write() as conn:
                        conn.execute(
                            "UPDATE bills SET autopay_date = ?, last_alerted_date = NULL, updated_at = ? WHERE id = ?",
                            (ap_date, now, bid),
                        )
                    self._send_json(200, {"ok": True, "id": bid, "autopay_date": ap_date})
                    return

                if action == "assign":
                    new_uid = int(body.get("assigned_to_user_id") or 0)
                    if new_uid <= 0:
                        self._send_error(400, "assigned_to_user_id required")
                        return
                    with ctx.db.write() as conn:
                        conn.execute(
                            "UPDATE bills SET assigned_to_user_id = ?, last_alerted_date = NULL, updated_at = ? WHERE id = ?",
                            (new_uid, now, bid),
                        )
                    self._send_json(200, {"ok": True, "id": bid, "assigned_to_user_id": new_uid})
                    return

            if path == "/api/bills/run-reminders":
                sent = run_daily_bill_reminders(ctx.db, ctx.settings, force=bool(body.get("force", True)))
                self._send_json(200, {"ok": True, "sent": sent})
                return

            if path == "/api/alerts/read-all":
                with ctx.db.write() as conn:
                    conn.execute("UPDATE alerts SET is_read = 1 WHERE user_id = ?", (user["id"],))
                self._send_json(200, {"ok": True})
                return

            m_alert_read = re.fullmatch(r"/api/alerts/(\d+)/read", path)
            if m_alert_read:
                with ctx.db.write() as conn:
                    conn.execute(
                        "UPDATE alerts SET is_read = 1 WHERE id = ? AND user_id = ?",
                        (int(m_alert_read.group(1)), user["id"]),
                    )
                self._send_json(200, {"ok": True})
                return

            if path == "/api/mailboxes":
                if not self._require_admin(user):
                    return
                label = str(body.get("label") or "").strip()
                imap_host = str(body.get("imap_host") or "imap.gmail.com").strip()
                imap_user = str(body.get("imap_user") or "").strip()
                subject_filter = str(body.get("subject_filter") or "").strip()
                body_filter = str(body.get("body_filter") or "").strip()
                filter_match = "all" if str(body.get("filter_match") or "any").lower() == "all" else "any"
                if not label or not imap_user:
                    self._send_error(400, "label and imap_user are required")
                    return
                owner_type = "joint" if body.get("owner_type") == "joint" else "personal"
                req_owner = body.get("owner_user_id")
                owner_uid = None if owner_type == "joint" else (int(req_owner) if str(req_owner or "").isdigit() else user["id"])
                with ctx.db.write() as conn:
                    mid = conn.execute(
                        "INSERT INTO mailboxes(label, owner_type, owner_user_id, imap_host, imap_port, imap_user, "
                        "password_env, password_value, folder, subject_filter, body_filter, filter_match, "
                        "use_ssl, default_account_id, enabled, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)",
                        (
                            label,
                            owner_type,
                            owner_uid,
                            imap_host,
                            int(body.get("imap_port") or 993),
                            imap_user,
                            str(body.get("password_env") or "").strip(),
                            str(body.get("password_value") or "").strip(),
                            str(body.get("folder") or "INBOX").strip(),
                            subject_filter,
                            body_filter,
                            filter_match,
                            1 if body.get("use_ssl", True) else 0,
                            int(body["default_account_id"]) if body.get("default_account_id") else None,
                            utc_now(),
                        ),
                    ).lastrowid
                self._send_json(201, {"ok": True, "id": mid})
                return

            if path == "/api/mailboxes/preview":
                if not self._require_admin(user):
                    return
                mailbox_id = int(body.get("mailbox_id") or 0)
                if mailbox_id <= 0:
                    self._send_error(400, "mailbox_id is required")
                    return
                with ctx.db.read() as conn:
                    mb = conn.execute("SELECT * FROM mailboxes WHERE id = ?", (mailbox_id,)).fetchone()
                if not mb:
                    self._send_error(404, "Mailbox not found")
                    return
                subj_f = str(body.get("subject_filter") if body.get("subject_filter") is not None else mb["subject_filter"] or "").strip()
                body_f = str(body.get("body_filter") if body.get("body_filter") is not None else mb["body_filter"] or "").strip()
                match_mode = "all" if str(body.get("filter_match") or mb["filter_match"] or "any").lower() == "all" else "any"
                limit = max(1, min(20, int(body.get("limit") or 5)))
                res = preview_mailbox_emails(
                    ctx.db,
                    ctx.settings,
                    mailbox_id=mailbox_id,
                    subject_filter=subj_f,
                    body_filter=body_f,
                    filter_match=match_mode,
                    limit=limit,
                    use_llm_fallback=bool(body.get("use_llm_fallback", False)),
                )
                self._send_json(200 if res.get("ok") else 400, res)
                return

            m_rule_toggle = re.fullmatch(r"/api/regex-rules/(\d+)/toggle", path)
            if m_rule_toggle:
                if not self._require_admin(user):
                    return
                rid = int(m_rule_toggle.group(1))
                with ctx.db.read() as conn:
                    r = conn.execute("SELECT id, enabled FROM regex_rules WHERE id = ?", (rid,)).fetchone()
                if not r:
                    self._send_error(404, "Rule not found")
                    return
                new_val = 1 if body.get("enabled", not bool(r["enabled"])) else 0
                with ctx.db.write() as conn:
                    conn.execute("UPDATE regex_rules SET enabled = ?, updated_at = ? WHERE id = ?", (new_val, utc_now(), rid))
                self._send_json(200, {"ok": True, "id": rid, "enabled": bool(new_val)})
                return

            if path == "/api/sync":
                if not self._require_admin(user):
                    return
                mailbox_id = body.get("mailbox_id")
                scope = f"mailbox:{int(mailbox_id)}" if mailbox_id else "all"
                logger.info("imap_pull_trigger user=%s scope=%s", user["username"], scope)
                if mailbox_id:
                    res = sync_mailbox(ctx.db, ctx.settings, int(mailbox_id))
                    results = [res]
                else:
                    results = sync_all_mailboxes(ctx.db, ctx.settings)
                logger.info(
                    "imap_pull_done user=%s scope=%s mailboxes=%d fetched=%d parsed_txn=%d parsed_bill=%d "
                    "skipped=%d duplicate=%d failed=%d errors=%d busy=%d",
                    user["username"],
                    scope,
                    len(results),
                    sum(int(r.get("fetched") or 0) for r in results),
                    sum(int(r.get("parsed_txn") or 0) for r in results),
                    sum(int(r.get("parsed_bill") or 0) for r in results),
                    sum(int(r.get("skipped") or 0) for r in results),
                    sum(int(r.get("duplicate") or 0) for r in results),
                    sum(int(r.get("failed") or 0) for r in results),
                    sum(1 for r in results if not r.get("ok", True)),
                    sum(1 for r in results if r.get("skipped_busy")),
                )
                self._send_json(200, {"ok": True, "results": results})
                return

            if path == "/api/llm-examples":
                if not self._require_admin(user):
                    return
                try:
                    ex = upsert_example(
                        ctx.db,
                        sender_email=str(body.get("sender_email") or ""),
                        sample_email=str(body.get("sample_email") or ""),
                        expected_json=body.get("expected_json"),
                        name=str(body.get("name") or ""),
                        subject_pattern=str(body.get("subject_pattern") or ""),
                        processing_context=str(body.get("processing_context") or ""),
                        enabled=bool(body.get("enabled", True)),
                        source="manual",
                    )
                    self._send_json(201, {"ok": True, "example": ex})
                except ValueError as exc:
                    self._send_error(400, str(exc))
                return

            m_log_reprocess = re.fullmatch(r"/api/email-logs/(\d+)/reprocess", path)
            if m_log_reprocess:
                if not self._require_admin(user):
                    return
                lid = int(m_log_reprocess.group(1))
                res = reprocess_email_log(ctx.db, ctx.settings, lid, fallback_owner_user_id=user["id"])
                self._send_json(200 if res.get("ok") else 400, res)
                return

            m_log_review = re.fullmatch(r"/api/email-logs/(\d+)/review", path)
            if m_log_review:
                if not self._require_admin(user):
                    return
                lid = int(m_log_review.group(1))
                with ctx.db.read() as conn:
                    prev_log = conn.execute("SELECT needs_review FROM email_logs WHERE id = ?", (lid,)).fetchone()
                    prev_review_count = _count_visible_needs_review(conn, user["id"])
                try:
                    res = apply_admin_review_to_email_log(
                        ctx.db,
                        ctx.settings,
                        lid,
                        expected_json=body.get("expected_json"),
                        apply_to_ledger=bool(body.get("apply_to_ledger", True)),
                        save_as_example=bool(body.get("save_as_example", False)),
                        example_name=str(body.get("example_name") or ""),
                        subject_pattern=str(body.get("subject_pattern") or ""),
                        processing_context=str(body.get("processing_context") or ""),
                    )
                    gam_delta = None
                    if prev_log and int(prev_log["needs_review"] or 0) == 1:
                        gam_delta = safe_record_gamification(
                            ctx.db,
                            user["id"],
                            "review_item",
                            entity_id=lid,
                            prev_review_count=prev_review_count,
                        )
                    res["gamification"] = gam_delta
                    self._send_json(200, res)
                except LookupError as exc:
                    self._send_error(404, str(exc))
                except ValueError as exc:
                    self._send_error(400, str(exc))
                return

            if path == "/api/ingest/email":
                if not self._require_admin(user):
                    return
                subject = str(body.get("subject") or "").strip()
                email_body = str(body.get("body") or "").strip()
                if not subject and not email_body:
                    self._send_error(400, "At least one of subject or body is required")
                    return
                owner_type = "joint" if body.get("owner_type") == "joint" else "personal"
                res = process_email_message(
                    ctx.db,
                    ctx.settings,
                    sender=str(body.get("sender") or "alerts@bank.example"),
                    subject=subject,
                    body=email_body,
                    received_at=str(body.get("received_at") or date.today().isoformat()),
                    owner_type=owner_type,
                    owner_user_id=None if owner_type == "joint" else user["id"],
                    dry_run=bool(body.get("dry_run", False)),
                    use_llm_fallback=bool(body.get("use_llm_fallback", True)),
                )
                self._send_json(200, res)
                return

            self._send_error(404, "Not found")

        def do_PUT(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            user = self._require_user()
            if not user:
                return
            try:
                body = self._read_json()
            except ValueError as exc:
                self._send_error(400, str(exc))
                return

            m_acct = re.fullmatch(r"/api/accounts/(\d+)", path)
            if m_acct:
                aid = int(m_acct.group(1))
                with ctx.db.read() as conn:
                    existing = conn.execute("SELECT * FROM accounts WHERE id = ? AND is_active = 1", (aid,)).fetchone()
                if not existing or (existing["owner_type"] == "personal" and existing["owner_user_id"] != user["id"]):
                    self._send_error(404, "Account not found")
                    return
                name = str(body.get("name", existing["name"])).strip()
                if not name:
                    self._send_error(400, "Account name is required")
                    return
                institution = str(body.get("institution", existing["institution"] or "")).strip()
                identifier = str(body.get("identifier", existing["identifier"] or "")).strip()
                acct_type = str(body.get("account_type", existing["account_type"]) or "bank")
                if acct_type not in ("bank", "credit_card", "investment", "wallet"):
                    acct_type = existing["account_type"]
                owner_type = str(body.get("owner_type", existing["owner_type"]) or "personal")
                if owner_type not in ("personal", "joint"):
                    owner_type = existing["owner_type"]
                if owner_type == "joint":
                    owner_user_id = None
                else:
                    req_uid = body.get("owner_user_id")
                    owner_user_id = int(req_uid) if str(req_uid or "").isdigit() else (existing["owner_user_id"] or user["id"])
                currency = str(body.get("currency", existing["currency"]) or ctx.settings.default_currency).upper()
                apply_existing = bool(body.get("apply_to_existing", True))
                cur_bal = existing["current_balance"]
                bal_updated_at = existing["balance_updated_at"]
                if "current_balance" in body:
                    raw_bal = body.get("current_balance")
                    if raw_bal in (None, ""):
                        cur_bal = None
                        bal_updated_at = None
                    else:
                        try:
                            parsed_bal = round(float(raw_bal), 2)
                            old_bal = existing["current_balance"]
                            if old_bal is None or abs(parsed_bal - float(old_bal)) > 0.001:
                                bal_updated_at = utc_now()
                            cur_bal = parsed_bal
                        except (TypeError, ValueError):
                            self._send_error(400, "Invalid current_balance")
                            return
                cred_lim = existing["credit_limit"]
                if "credit_limit" in body:
                    raw_lim = body.get("credit_limit")
                    if raw_lim in (None, ""):
                        cred_lim = None
                    else:
                        try:
                            cred_lim = round(float(raw_lim), 2)
                        except (TypeError, ValueError):
                            self._send_error(400, "Invalid credit_limit")
                            return
                now = utc_now()
                with ctx.db.write() as conn:
                    conn.execute(
                        "UPDATE accounts SET name = ?, institution = ?, account_type = ?, owner_type = ?, "
                        "owner_user_id = ?, identifier = ?, currency = ?, current_balance = ?, credit_limit = ?, balance_updated_at = ? WHERE id = ?",
                        (name, institution, acct_type, owner_type, owner_user_id, identifier, currency, cur_bal, cred_lim, bal_updated_at, aid),
                    )
                    if apply_existing and (
                        owner_type != existing["owner_type"] or owner_user_id != existing["owner_user_id"]
                    ):
                        if owner_type == "joint":
                            conn.execute(
                                "UPDATE transactions SET owner_user_id = NULL, is_shared = 1, updated_at = ? WHERE account_id = ?",
                                (now, aid),
                            )
                        else:
                            conn.execute(
                                "UPDATE transactions SET owner_user_id = ?, is_shared = 0, shared_by_user_id = NULL, shared_at = NULL, updated_at = ? WHERE account_id = ?",
                                (owner_user_id, now, aid),
                            )
                self._send_json(200, {"ok": True, "id": aid})
                return

            m_story_put = re.fullmatch(r"/api/stories/(\d+)", path)
            if m_story_put:
                sid = int(m_story_put.group(1))
                with ctx.db.read() as conn:
                    existing = conn.execute("SELECT * FROM stories WHERE id = ?", (sid,)).fetchone()
                if not existing or existing["owner_user_id"] != user["id"]:
                    self._send_error(404, "Story not found")
                    return
                title = str(body.get("title", existing["title"])).strip()
                if not title:
                    self._send_error(400, "Story title is required")
                    return
                status_val = str(body.get("status", existing["status"])).lower()
                if status_val not in ("open", "settled"):
                    status_val = existing["status"]
                with ctx.db.write() as conn:
                    conn.execute(
                        "UPDATE stories SET title = ?, notes = ?, is_shared = ?, status = ?, exclude_from_totals = ?, updated_at = ? WHERE id = ?",
                        (
                            title[:120],
                            str(body.get("notes", existing["notes"] or "")).strip()[:500],
                            1 if body.get("is_shared", bool(existing["is_shared"])) else 0,
                            status_val,
                            1 if body.get("exclude_from_totals", bool(existing["exclude_from_totals"])) else 0,
                            utc_now(),
                            sid,
                        ),
                    )
                self._send_json(200, {"ok": True, "id": sid})
                return

            m_txn_put = re.fullmatch(r"/api/transactions/(\d+)", path)
            if m_txn_put:
                tid = int(m_txn_put.group(1))
                with ctx.db.read() as conn:
                    existing = conn.execute(
                        "SELECT t.*, a.owner_type AS acct_owner_type, a.identifier AS acct_identifier, "
                        "a.institution AS acct_institution "
                        "FROM transactions t JOIN accounts a ON a.id = t.account_id WHERE t.id = ?",
                        (tid,),
                    ).fetchone()
                if not existing or (existing["acct_owner_type"] == "personal" and existing["owner_user_id"] != user["id"]):
                    self._send_error(404, "Transaction not found")
                    return
                new_type = str(body.get("category_type", existing["category_type"]) or existing["category_type"]).strip().lower()
                if new_type not in VALID_TXN_TYPES:
                    self._send_error(400, "Invalid category_type")
                    return
                default_dir, default_cat = TXN_TYPE_DEFAULTS[new_type]
                raw_dir = str(body.get("direction") or "").strip().lower()
                if raw_dir in ("debit", "credit"):
                    new_dir = raw_dir
                elif new_type != existing["category_type"] and default_dir is not None:
                    new_dir = default_dir
                else:
                    new_dir = str(existing["direction"] or "debit")
                try:
                    new_amt = round(float(body.get("amount", existing["amount"])), 2)
                except (TypeError, ValueError):
                    self._send_error(400, "Invalid amount")
                    return
                if new_amt <= 0:
                    self._send_error(400, "Amount must be positive")
                    return
                new_date = str(body.get("txn_date", existing["txn_date"]) or existing["txn_date"]).strip()[:10]
                if "txn_time" in body:
                    raw_time = str(body.get("txn_time") or "").strip()
                    m_time = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)(?::[0-5]\d)?", raw_time)
                    new_time = f"{int(m_time.group(1)):02d}:{int(m_time.group(2)):02d}" if m_time else ""
                else:
                    new_time = str(existing["txn_time"] or "")
                new_ts = str(existing["txn_ts"] or "")
                if "txn_time" in body or new_date != str(existing["txn_date"] or "")[:10]:
                    if new_date and new_time:
                        try:
                            local_dt = datetime.fromisoformat(f"{new_date}T{new_time}:00").replace(tzinfo=get_local_tz())
                            new_ts = local_dt.astimezone(timezone.utc).isoformat(timespec="seconds")
                        except ValueError:
                            new_ts = ""
                    else:
                        new_ts = ""
                new_cat = str(body.get("category", "")).strip() if "category" in body else str(existing["category"] or default_cat)
                if not new_cat:
                    new_cat = default_cat
                new_merchant = str(body.get("merchant", existing["merchant"]) or "Merchant NA").strip()[:80]
                new_desc = str(body.get("description", existing["description"] or "")).strip()[:200]
                new_notes = str(body.get("notes", existing["notes"] or "")).strip()[:500]
                new_tags = normalize_tags(body.get("tags")) if "tags" in body else str(existing["tags"] or "")
                to_uid_val = existing["settlement_to_user_id"]
                if new_type == "settlement":
                    raw_to = body.get("settlement_to_user_id")
                    if str(raw_to or "").isdigit():
                        to_uid_val = int(raw_to)
                    elif not to_uid_val:
                        with ctx.db.read() as conn:
                            other_u = conn.execute(
                                "SELECT id FROM users WHERE id != ? ORDER BY id ASC LIMIT 1",
                                (user["id"],),
                            ).fetchone()
                        to_uid_val = int(other_u["id"]) if other_u else None
                else:
                    to_uid_val = None
                financial_changed = (
                    abs(new_amt - float(existing["amount"] or 0.0)) > 0.001
                    or new_dir != str(existing["direction"] or "")
                    or new_type != str(existing["category_type"] or "")
                )
                new_tkind = (
                    "settlement"
                    if new_type == "settlement"
                    else (
                        "borrowed"
                        if new_type == "borrowed"
                        else (str(existing["transfer_kind"] or "") if new_type == "self_transfer" else "")
                    )
                )
                now = utc_now()
                cleared_review_email_id: int | None = None
                prev_review_count: int | None = None
                with ctx.db.write() as conn:
                    new_delta = _reconcile_txn_balance_change(
                        conn,
                        int(existing["account_id"]),
                        old_balance_delta=existing["balance_delta"],
                        available_balance=existing["available_balance"],
                        new_direction=new_dir,
                        new_category_type=new_type,
                        new_amount=new_amt,
                        new_transfer_kind=new_tkind,
                        txn_ts=new_ts,
                        txn_date=new_date,
                        txn_time=new_time,
                        allow_initial_apply=financial_changed,
                    )
                    conn.execute(
                        "UPDATE transactions SET txn_date = ?, txn_time = ?, txn_ts = ?, amount = ?, direction = ?, category_type = ?, "
                        "category = ?, merchant = ?, description = ?, notes = ?, tags = ?, balance_delta = ?, "
                        "transfer_pair_id = CASE WHEN ? IN ('self_transfer', 'settlement', 'borrowed') THEN transfer_pair_id ELSE NULL END, "
                        "transfer_kind = CASE WHEN ? = 'settlement' THEN 'settlement' WHEN ? = 'borrowed' THEN 'borrowed' "
                        "WHEN ? = 'self_transfer' THEN transfer_kind ELSE '' END, "
                        "settlement_to_user_id = ?, "
                        "is_shared = CASE WHEN ? IN ('settlement', 'borrowed') THEN 0 ELSE is_shared END, "
                        "updated_at = ? WHERE id = ?",
                        (
                            new_date, new_time, new_ts, new_amt, new_dir, new_type, new_cat[:40], new_merchant, new_desc, new_notes, new_tags, new_delta,
                            new_type, new_type, new_type, new_type, to_uid_val, new_type, now, tid,
                        ),
                    )
                    if body.get("clear_review", True) and existing["raw_email_id"]:
                        email_id = int(existing["raw_email_id"])
                        rev_row = conn.execute(
                            "SELECT needs_review FROM email_logs WHERE id = ?",
                            (email_id,),
                        ).fetchone()
                        if rev_row and int(rev_row["needs_review"] or 0) == 1:
                            prev_review_count = _count_visible_needs_review(conn, user["id"])
                            cleared_review_email_id = email_id
                        conn.execute(
                            "UPDATE email_logs SET needs_review = 0, review_reason = '' WHERE id = ?",
                            (email_id,),
                        )
                saved_rule = None
                if body.get("create_merchant_rule") and new_merchant and new_merchant.lower() not in ("merchant na", "manual entry"):
                    try:
                        saved_rule = upsert_merchant_rule(
                            ctx.db,
                            user["id"],
                            pattern=new_merchant,
                            category=new_cat[:40],
                            category_type=new_type,
                            apply_existing=bool(body.get("apply_rule_existing", True)),
                        )
                    except Exception as exc:
                        logger.warning("create_merchant_rule_failed txn=%s err=%s", tid, exc)
                saved_example = None
                if body.get("save_as_example") and existing["raw_email_id"] and (user.get("role") or "member") == "admin":
                    try:
                        expected_payload = {
                            "kind": "transaction",
                            "transaction": {
                                "txn_date": new_date,
                                "txn_time": new_time,
                                "amount": new_amt,
                                "currency": str(existing["currency"] or ctx.settings.default_currency),
                                "direction": new_dir,
                                "category_type": new_type,
                                "category": new_cat[:40],
                                "merchant": new_merchant,
                                "description": new_desc,
                                "reference_id": str(existing["reference_id"] or ""),
                                "account_identifier": str(existing["acct_identifier"] or ""),
                                "institution": str(existing["acct_institution"] or ""),
                            },
                        }
                        rev = apply_admin_review_to_email_log(
                            ctx.db,
                            ctx.settings,
                            int(existing["raw_email_id"]),
                            expected_json=expected_payload,
                            apply_to_ledger=False,
                            save_as_example=True,
                        )
                        saved_example = rev.get("saved_example")
                    except Exception as exc:
                        logger.warning("save_as_example_from_txn_failed txn=%s err=%s", tid, exc)
                budget_alerts = check_budget_alerts(ctx.db, ctx.settings, month=new_date[:7])
                gam_delta = None
                if cleared_review_email_id is not None:
                    gam_delta = safe_record_gamification(
                        ctx.db,
                        user["id"],
                        "review_item",
                        entity_id=cleared_review_email_id,
                        prev_review_count=prev_review_count,
                    )
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "id": tid,
                        "direction": new_dir,
                        "category_type": new_type,
                        "category": new_cat[:40],
                        "amount": new_amt,
                        "txn_date": new_date,
                        "merchant": new_merchant,
                        "description": new_desc,
                        "notes": new_notes,
                        "tags": new_tags,
                        "saved_rule": saved_rule,
                        "saved_example": saved_example,
                        "budget_alerts_sent": len(budget_alerts),
                        "gamification": gam_delta,
                    },
                )
                return

            m_ex_put = re.fullmatch(r"/api/llm-examples/(\d+)", path)
            if m_ex_put:
                if not self._require_admin(user):
                    return
                eid = int(m_ex_put.group(1))
                try:
                    ex = upsert_example(
                        ctx.db,
                        sender_email=str(body.get("sender_email") or ""),
                        sample_email=str(body.get("sample_email") or ""),
                        expected_json=body.get("expected_json"),
                        name=str(body.get("name") or ""),
                        subject_pattern=str(body.get("subject_pattern") or ""),
                        processing_context=str(body.get("processing_context") or ""),
                        enabled=bool(body.get("enabled", True)),
                        example_id=eid,
                    )
                    self._send_json(200, {"ok": True, "example": ex})
                except ValueError as exc:
                    self._send_error(400, str(exc))
                return

            m_mb_put = re.fullmatch(r"/api/mailboxes/(\d+)", path)
            if m_mb_put:
                if not self._require_admin(user):
                    return
                mid = int(m_mb_put.group(1))
                with ctx.db.read() as conn:
                    existing = conn.execute("SELECT * FROM mailboxes WHERE id = ?", (mid,)).fetchone()
                if not existing:
                    self._send_error(404, "Mailbox not found")
                    return
                subj_f = str(body.get("subject_filter", existing["subject_filter"] or "")).strip()
                body_f = str(body.get("body_filter", existing["body_filter"] or "")).strip()
                match_mode = "all" if str(body.get("filter_match", existing["filter_match"] or "any")).lower() == "all" else "any"
                with ctx.db.write() as conn:
                    conn.execute(
                        "UPDATE mailboxes SET label = ?, folder = ?, subject_filter = ?, body_filter = ?, "
                        "filter_match = ?, enabled = ? WHERE id = ?",
                        (
                            str(body.get("label", existing["label"])).strip() or existing["label"],
                            str(body.get("folder", existing["folder"])).strip() or "INBOX",
                            subj_f,
                            body_f,
                            match_mode,
                            1 if body.get("enabled", bool(existing["enabled"])) else 0,
                            mid,
                        ),
                    )
                self._send_json(200, {"ok": True, "id": mid})
                return

            m_hold_put = re.fullmatch(r"/api/indmoney/holdings/(\d+)", path)
            if m_hold_put:
                try:
                    item = update_holding(
                        ctx.db,
                        user["id"],
                        int(m_hold_put.group(1)),
                        body,
                        base_currency=ctx.settings.default_currency,
                    )
                except ValueError as exc:
                    self._send_error(400, str(exc))
                    return
                if not item:
                    self._send_error(404, "Holding not found")
                    return
                self._send_json(200, {"ok": True, "holding": item})
                return

            m_dep_put = re.fullmatch(r"/api/deposits/(\d+)", path)
            if m_dep_put:
                try:
                    item = update_deposit(ctx.db, user["id"], int(m_dep_put.group(1)), body)
                except ValueError as exc:
                    self._send_error(400, str(exc))
                    return
                if not item:
                    self._send_error(404, "Deposit not found")
                    return
                self._send_json(200, {"ok": True, "deposit": item})
                return

            self._send_error(404, "Not found")

        def do_DELETE(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            user = self._require_user()
            if not user:
                return

            m_split_del = re.fullmatch(r"/api/transactions/(\d+)/split", path)
            if m_split_del:
                tid = int(m_split_del.group(1))
                try:
                    ok = delete_transaction_split(ctx.db, tid, user["id"])
                except LookupError as exc:
                    self._send_error(404, str(exc))
                    return
                if not ok:
                    self._send_error(404, "Split not found")
                    return
                self._send_json(200, {"ok": True, "transaction_id": tid})
                return

            m_txn = re.fullmatch(r"/api/transactions/(\d+)", path)
            if m_txn:
                tid = int(m_txn.group(1))
                with ctx.db.read() as conn:
                    row = conn.execute(
                        "SELECT t.id, t.account_id, t.owner_user_id, t.available_balance, t.balance_delta, a.owner_type "
                        "FROM transactions t JOIN accounts a ON a.id = t.account_id WHERE t.id = ?",
                        (tid,),
                    ).fetchone()
                if not row or (row["owner_type"] == "personal" and row["owner_user_id"] != user["id"]):
                    self._send_error(404, "Transaction not found")
                    return
                with ctx.db.write() as conn:
                    _revert_txn_balance_delta(
                        conn,
                        int(row["account_id"]),
                        row["balance_delta"],
                        row["available_balance"],
                    )
                    conn.execute("UPDATE transactions SET transfer_pair_id = NULL WHERE transfer_pair_id = ?", (tid,))
                    conn.execute("UPDATE email_logs SET linked_txn_id = NULL WHERE linked_txn_id = ?", (tid,))
                    conn.execute("DELETE FROM transactions WHERE id = ?", (tid,))
                self._send_json(200, {"ok": True})
                return

            m_mb = re.fullmatch(r"/api/mailboxes/(\d+)", path)
            if m_mb:
                if not self._require_admin(user):
                    return
                mid = int(m_mb.group(1))
                with ctx.db.read() as conn:
                    row = conn.execute("SELECT * FROM mailboxes WHERE id = ?", (mid,)).fetchone()
                if not row:
                    self._send_error(404, "Mailbox not found")
                    return
                with ctx.db.write() as conn:
                    conn.execute("DELETE FROM mailboxes WHERE id = ?", (mid,))
                self._send_json(200, {"ok": True})
                return

            m_story_rm_txn = re.fullmatch(r"/api/stories/(\d+)/transactions/(\d+)", path)
            if m_story_rm_txn:
                sid = int(m_story_rm_txn.group(1))
                tid = int(m_story_rm_txn.group(2))
                with ctx.db.read() as conn:
                    story = conn.execute("SELECT * FROM stories WHERE id = ?", (sid,)).fetchone()
                if not story or (not story["is_shared"] and story["owner_user_id"] != user["id"]):
                    self._send_error(404, "Story not found")
                    return
                with ctx.db.write() as conn:
                    conn.execute("DELETE FROM story_transactions WHERE story_id = ? AND transaction_id = ?", (sid, tid))
                    conn.execute("UPDATE stories SET updated_at = ? WHERE id = ?", (utc_now(), sid))
                self._send_json(200, {"ok": True})
                return

            m_story_del = re.fullmatch(r"/api/stories/(\d+)", path)
            if m_story_del:
                sid = int(m_story_del.group(1))
                with ctx.db.read() as conn:
                    story = conn.execute("SELECT * FROM stories WHERE id = ?", (sid,)).fetchone()
                if not story or story["owner_user_id"] != user["id"]:
                    self._send_error(404, "Story not found")
                    return
                with ctx.db.write() as conn:
                    conn.execute("DELETE FROM stories WHERE id = ?", (sid,))
                self._send_json(200, {"ok": True})
                return

            if path == "/api/timeline":
                res = clear_user_timeline(ctx.db, user["id"])
                self._send_json(200, {"ok": True, **res})
                return

            m_place_del = re.fullmatch(r"/api/timeline/places/(\d+)", path)
            if m_place_del:
                ok = delete_saved_place(ctx.db, user["id"], int(m_place_del.group(1)))
                if not ok:
                    self._send_error(404, "Saved place not found")
                    return
                self._send_json(200, {"ok": True})
                return

            m_ex_del = re.fullmatch(r"/api/llm-examples/(\d+)", path)
            if m_ex_del:
                if not self._require_admin(user):
                    return
                ok = delete_example(ctx.db, int(m_ex_del.group(1)))
                if not ok:
                    self._send_error(404, "Example not found")
                    return
                self._send_json(200, {"ok": True})
                return

            m_mrule_del = re.fullmatch(r"/api/merchant-rules/(\d+)", path)
            if m_mrule_del:
                ok = delete_merchant_rule(ctx.db, user["id"], int(m_mrule_del.group(1)))
                if not ok:
                    self._send_error(404, "Merchant rule not found")
                    return
                self._send_json(200, {"ok": True})
                return

            m_hold_del = re.fullmatch(r"/api/indmoney/holdings/(\d+)", path)
            if m_hold_del:
                ok = delete_holding(ctx.db, user["id"], int(m_hold_del.group(1)), base_currency=ctx.settings.default_currency)
                if not ok:
                    self._send_error(404, "Holding not found")
                    return
                self._send_json(200, {"ok": True})
                return

            m_dep_del = re.fullmatch(r"/api/deposits/(\d+)", path)
            if m_dep_del:
                ok = delete_deposit(ctx.db, user["id"], int(m_dep_del.group(1)))
                if not ok:
                    self._send_error(404, "Deposit not found")
                    return
                self._send_json(200, {"ok": True})
                return

            m_budget_del = re.fullmatch(r"/api/budgets/(\d+)", path)
            if m_budget_del:
                ok = delete_budget(ctx.db, user["id"], int(m_budget_del.group(1)))
                if not ok:
                    self._send_error(404, "Budget not found")
                    return
                self._send_json(200, {"ok": True})
                return

            m_ch_del = re.fullmatch(r"/api/gamification/challenges/(\d+)", path)
            if m_ch_del:
                ok = delete_home_challenge(ctx.db, int(m_ch_del.group(1)))
                if not ok:
                    self._send_error(404, "Challenge not found")
                    return
                self._send_json(200, {"ok": True, "id": int(m_ch_del.group(1))})
                return

            m_rule_del = re.fullmatch(r"/api/regex-rules/(\d+)", path)
            if m_rule_del:
                if not self._require_admin(user):
                    return
                with ctx.db.write() as conn:
                    conn.execute("DELETE FROM regex_rules WHERE id = ?", (int(m_rule_del.group(1)),))
                self._send_json(200, {"ok": True})
                return

            self._send_error(404, "Not found")

    return Handler


class QuietThreadingHTTPServer(ThreadingHTTPServer):
    """Suppress noisy tracebacks when mobile browsers close idle keep-alive sockets."""

    def handle_error(self, request: Any, client_address: Any) -> None:
        import sys

        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, BrokenPipeError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def create_server(db: Database, settings: Settings) -> ThreadingHTTPServer:
    install_log_buffer(500)
    ctx = AppContext(db, settings)
    handler = make_handler(ctx)
    return QuietThreadingHTTPServer((settings.host, settings.port), handler)
