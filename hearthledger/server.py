from __future__ import annotations

import json
import mimetypes
import re
from datetime import date, timedelta
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .analytics import get_dashboard_summary
from .auth import create_session_token, hash_password, verify_password, verify_session_token
from .billing import format_money, match_transaction_to_bills, run_daily_bill_reminders
from .config import Settings
from .db import Database, utc_now
from .demo import seed_demo_data
from .imap_sync import (
    preview_mailbox_emails,
    process_email_message,
    sync_all_mailboxes,
    sync_mailbox,
)
from .judge import get_judge_status
from .llm import fetch_openrouter_models
from .parser import compute_bill_dedup_hash, compute_txn_dedup_hash

SESSION_COOKIE = "hl_session"


class AppContext:
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings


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

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if length == 0:
                return {}
            if length > 2_000_000:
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

        # --- Route dispatch ---
        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = {k: v[0] for k, v in parse_qs(parsed.query).items()}

            if not path.startswith("/api/"):
                self._serve_static(path)
                return

            if path == "/api/health":
                self._send_json(200, {"ok": True, "service": "hearthledger"})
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
                saved = ctx.db.get_setting("openrouter_model", "").strip()
                self._send_json(
                    200,
                    {
                        "openrouter_configured": bool(ctx.settings.openrouter_api_key),
                        "openrouter_model": saved or ctx.settings.openrouter_model,
                        "env_default_model": ctx.settings.openrouter_model,
                        "is_overridden": bool(saved),
                    },
                )
                return

            if path == "/api/settings/llm/models":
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
                # Hide partner's webhook/telegram identifiers except own
                out = []
                for r in rows:
                    d = dict(r)
                    if d["id"] != user["id"]:
                        d["ntfy_topic"] = ""
                        d["telegram_chat_id"] = ""
                        d["webhook_url"] = ""
                    out.append(d)
                self._send_json(200, {"users": out})
                return

            if path == "/api/dashboard":
                self._send_json(200, get_dashboard_summary(ctx.db, user["id"], qs.get("month")))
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
                if q:
                    where.append("(LOWER(t.merchant) LIKE ? OR LOWER(t.description) LIKE ? OR LOWER(t.category) LIKE ?)")
                    like = f"%{q}%"
                    params.extend([like, like, like])

                sql = f"""
                    SELECT t.*, a.name AS account_name, a.identifier AS account_identifier,
                           a.owner_type AS account_owner_type,
                           a.account_type, u.display_name AS owner_name
                    FROM transactions t
                    JOIN accounts a ON a.id = t.account_id
                    LEFT JOIN users u ON u.id = t.owner_user_id
                    WHERE {' AND '.join(where)}
                    ORDER BY t.txn_date DESC, t.id DESC
                    LIMIT ?
                """
                params.append(limit)
                with ctx.db.read() as conn:
                    rows = conn.execute(sql, params).fetchall()
                items = []
                for r in rows:
                    d = dict(r)
                    d["is_shared"] = bool(d["is_shared"])
                    d["can_toggle_share"] = d["account_owner_type"] == "personal" and d["owner_user_id"] == user["id"]
                    items.append(d)
                self._send_json(200, {"transactions": items})
                return

            if path == "/api/bills":
                status_filter = qs.get("status", "active")  # active | all | paid | silenced
                where = ["(b.is_shared = 1 OR b.assigned_to_user_id = ?)"]
                params = [user["id"]]
                if status_filter == "active":
                    where.append("b.status IN ('pending', 'partial')")
                elif status_filter == "paid":
                    where.append("b.status = 'paid'")
                with ctx.db.read() as conn:
                    rows = conn.execute(
                        f"""
                        SELECT b.*, u.display_name AS assigned_name, a.name AS account_name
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
                    out.append(d)
                self._send_json(200, {"bills": out})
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
                with ctx.db.read() as conn:
                    rows = conn.execute(
                        """
                        SELECT id, label, owner_type, owner_user_id, imap_host, imap_port, imap_user,
                               password_env, folder, subject_filter, body_filter, filter_match,
                               use_ssl, default_account_id, last_uid, last_synced_at,
                               last_error, enabled, created_at,
                               CASE WHEN password_value != '' THEN 1 ELSE 0 END AS has_db_password
                        FROM mailboxes
                        WHERE owner_type = 'joint' OR owner_user_id = ?
                        ORDER BY id ASC
                        """,
                        (user["id"],),
                    ).fetchall()
                self._send_json(200, {"mailboxes": [dict(r) for r in rows]})
                return

            if path == "/api/judge/status":
                self._send_json(200, get_judge_status(ctx.db))
                return

            if path == "/api/regex-rules":
                with ctx.db.read() as conn:
                    rows = conn.execute(
                        "SELECT * FROM regex_rules ORDER BY enabled DESC, hits DESC, id DESC"
                    ).fetchall()
                self._send_json(200, {"rules": [dict(r) for r in rows]})
                return

            if path == "/api/email-logs":
                with ctx.db.read() as conn:
                    rows = conn.execute(
                        """
                        SELECT e.id, e.mailbox_id, e.sender, e.subject, e.body_preview, e.received_at,
                               e.status, e.parse_method, e.matched_rule_id, e.parsed_json,
                               e.llm_model, e.llm_tokens, e.judge_verdict, e.judge_reason,
                               e.judge_model, e.judge_tokens, e.judge_date, e.detail, e.created_at
                        FROM email_logs e
                        LEFT JOIN mailboxes m ON m.id = e.mailbox_id
                        WHERE e.mailbox_id IS NULL OR m.owner_type = 'joint' OR m.owner_user_id = ?
                        ORDER BY e.id DESC
                        LIMIT 60
                        """,
                        (user["id"],),
                    ).fetchall()
                    stats = conn.execute(
                        """
                        SELECT
                            COUNT(*) AS total,
                            COALESCE(SUM(CASE WHEN parse_method = 'llm' THEN 1 ELSE 0 END), 0) AS llm_calls,
                            COALESCE(SUM(CASE WHEN parse_method = 'learned_regex' THEN 1 ELSE 0 END), 0) AS learned_hits,
                            COALESCE(SUM(llm_tokens), 0) AS llm_tokens,
                            COALESCE(SUM(judge_tokens), 0) AS judge_tokens
                        FROM email_logs
                        """
                    ).fetchone()
                self._send_json(
                    200,
                    {"logs": [dict(r) for r in rows], "stats": dict(stats), "judge": get_judge_status(ctx.db)},
                )
                return

            self._send_error(404, "Not found")

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                body = self._read_json()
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
                model = str(body.get("openrouter_model") or "").strip()
                if not model:
                    with ctx.db.write() as conn:
                        conn.execute("DELETE FROM app_settings WHERE key = 'openrouter_model'")
                    effective = ctx.settings.openrouter_model
                else:
                    ctx.db.set_setting("openrouter_model", model[:120])
                    effective = model[:120]
                self._send_json(200, {"ok": True, "openrouter_model": effective, "is_overridden": bool(model)})
                return

            if path == "/api/profile/notifications":
                ntfy = str(body.get("ntfy_topic") or "").strip()
                tg = str(body.get("telegram_chat_id") or "").strip()
                wh = str(body.get("webhook_url") or "").strip()
                split_mode = str(body.get("default_split_mode") or "joint_covered")
                if split_mode not in ("joint_covered", "split_50_50", "custom"):
                    split_mode = "joint_covered"
                with ctx.db.write() as conn:
                    conn.execute(
                        "UPDATE users SET ntfy_topic = ?, telegram_chat_id = ?, webhook_url = ?, default_split_mode = ? WHERE id = ?",
                        (ntfy, tg, wh, split_mode, user["id"]),
                    )
                self._send_json(200, {"ok": True})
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
                with ctx.db.write() as conn:
                    aid = conn.execute(
                        "INSERT INTO accounts(name, institution, account_type, owner_type, owner_user_id, identifier, currency, is_active, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)",
                        (
                            name,
                            str(body.get("institution") or "").strip(),
                            acct_type,
                            owner_type,
                            owner_user_id,
                            str(body.get("identifier") or "").strip(),
                            str(body.get("currency") or ctx.settings.default_currency).upper(),
                            utc_now(),
                        ),
                    ).lastrowid
                self._send_json(201, {"ok": True, "id": aid})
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
                txn_date = str(body.get("txn_date") or date.today().isoformat())
                direction = "credit" if body.get("direction") == "credit" else "debit"
                cat_type = str(body.get("category_type") or "expense")
                if cat_type not in ("expense", "income", "investment", "self_transfer", "bill_payment"):
                    cat_type = "expense"
                category = str(body.get("category") or "General").strip()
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
                dedup_hash = compute_txn_dedup_hash(account_id, txn_date, amount, direction, merchant, ref or f"man-{now}")
                with ctx.db.write() as conn:
                    tid = conn.execute(
                        "INSERT INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                        "category_type, category, merchant, description, reference_id, dedup_hash, is_shared, "
                        "shared_by_user_id, shared_at, split_mode, home_share_pct, source, parse_method, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'manual', 'manual', ?, ?)",
                        (
                            account_id,
                            acct["owner_user_id"],
                            txn_date,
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
                            now,
                            now,
                        ),
                    ).lastrowid
                matched = match_transaction_to_bills(ctx.db, int(tid), ctx.settings)
                self._send_json(201, {"ok": True, "id": tid, "matched_bills": matched})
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
                pct = float(body.get("home_share_pct", row["home_share_pct"] if row["home_share_pct"] else 100.0))
                pct = max(0.0, min(100.0, pct))
                now = utc_now()
                with ctx.db.write() as conn:
                    conn.execute(
                        "UPDATE transactions SET is_shared = ?, shared_by_user_id = ?, shared_at = ?, "
                        "split_mode = ?, home_share_pct = ?, updated_at = ? WHERE id = ?",
                        (new_shared, user["id"] if new_shared else None, now if new_shared else None, split_mode, pct, now, tid),
                    )
                self._send_json(200, {"ok": True, "id": tid, "is_shared": bool(new_shared), "split_mode": split_mode, "home_share_pct": pct})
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
                dhash = compute_bill_dedup_hash(biller, str(body.get("account_identifier") or ""), due_date, total_due)
                with ctx.db.write() as conn:
                    bid = conn.execute(
                        "INSERT INTO bills(account_id, biller_name, bill_type, account_identifier, statement_key, "
                        "total_amount_due, minimum_amount_due, paid_amount, currency, due_date, assigned_to_user_id, "
                        "is_shared, status, source, parse_method, dedup_hash, notes, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, 0.0, ?, ?, ?, ?, 'pending', 'manual', 'manual', ?, ?, ?, ?)",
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
                            assigned_id,
                            is_shared,
                            dhash,
                            str(body.get("notes") or "").strip(),
                            now,
                            now,
                        ),
                    ).lastrowid
                self._send_json(201, {"ok": True, "id": bid})
                return

            m_bill_action = re.fullmatch(r"/api/bills/(\d+)/(silence|unsilence|mark-paid|assign)", path)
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
                    amt = body.get("amount")
                    total_due = float(bill["total_amount_due"])
                    pay_amt = float(amt) if amt is not None else max(0.0, total_due - float(bill["paid_amount"]))
                    if pay_amt <= 0:
                        pay_amt = total_due
                    with ctx.db.write() as conn:
                        conn.execute(
                            "INSERT INTO bill_payments(bill_id, transaction_id, amount, paid_date, note, created_at) "
                            "VALUES (?, NULL, ?, ?, ?, ?)",
                            (bid, round(pay_amt, 2), date.today().isoformat(), str(body.get("note") or "Marked paid manually"), now),
                        )
                        new_paid = float(
                            conn.execute("SELECT COALESCE(SUM(amount), 0) AS s FROM bill_payments WHERE bill_id = ?", (bid,)).fetchone()["s"]
                        )
                        status = "paid" if new_paid >= total_due - 1.0 else "partial"
                        conn.execute(
                            "UPDATE bills SET paid_amount = ?, status = ?, paid_at = ?, silenced_until = NULL, updated_at = ? WHERE id = ?",
                            (round(new_paid, 2), status, now if status == "paid" else None, now, bid),
                        )
                    self._send_json(200, {"ok": True, "id": bid, "status": status, "paid_amount": round(new_paid, 2)})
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
                label = str(body.get("label") or "").strip()
                imap_host = str(body.get("imap_host") or "imap.gmail.com").strip()
                imap_user = str(body.get("imap_user") or "").strip()
                subject_filter = str(body.get("subject_filter") or "").strip()
                body_filter = str(body.get("body_filter") or "").strip()
                filter_match = "all" if str(body.get("filter_match") or "any").lower() == "all" else "any"
                if not label or not imap_user:
                    self._send_error(400, "label and imap_user are required")
                    return
                if not subject_filter and not body_filter:
                    self._send_error(400, "Provide at least one filter: Subject filter or Body filter (or both)")
                    return
                owner_type = "joint" if body.get("owner_type") == "joint" else "personal"
                owner_uid = None if owner_type == "joint" else user["id"]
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
                mailbox_id = int(body.get("mailbox_id") or 0)
                if mailbox_id <= 0:
                    self._send_error(400, "mailbox_id is required")
                    return
                with ctx.db.read() as conn:
                    mb = conn.execute("SELECT * FROM mailboxes WHERE id = ?", (mailbox_id,)).fetchone()
                if not mb or (mb["owner_type"] == "personal" and mb["owner_user_id"] != user["id"]):
                    self._send_error(404, "Mailbox not found")
                    return
                subj_f = str(body.get("subject_filter") if body.get("subject_filter") is not None else mb["subject_filter"] or "").strip()
                body_f = str(body.get("body_filter") if body.get("body_filter") is not None else mb["body_filter"] or "").strip()
                if not subj_f and not body_f:
                    self._send_error(400, "Provide at least one filter: Subject filter or Body filter (or both)")
                    return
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
                    run_judge=bool(body.get("run_judge", False)),
                )
                self._send_json(200 if res.get("ok") else 400, res)
                return

            if path == "/api/judge/settings":
                if body.get("enabled") is not None:
                    ctx.db.set_setting("judge_enabled", "1" if body.get("enabled") else "0")
                if body.get("daily_sample_limit") is not None:
                    try:
                        lim = max(0, min(500, int(body.get("daily_sample_limit"))))
                        ctx.db.set_setting("judge_daily_sample_limit", str(lim))
                    except (TypeError, ValueError):
                        self._send_error(400, "daily_sample_limit must be an integer")
                        return
                if body.get("random_seed") is not None:
                    seed = str(body.get("random_seed") or "").strip()[:80]
                    if seed:
                        ctx.db.set_setting("judge_random_seed", seed)
                if body.get("reset_start_date"):
                    ctx.db.set_setting("judge_started_at", date.today().isoformat())
                self._send_json(200, {"ok": True, "judge": get_judge_status(ctx.db)})
                return

            m_rule_toggle = re.fullmatch(r"/api/regex-rules/(\d+)/toggle", path)
            if m_rule_toggle:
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
                mailbox_id = body.get("mailbox_id")
                if mailbox_id:
                    res = sync_mailbox(ctx.db, ctx.settings, int(mailbox_id))
                    self._send_json(200, {"ok": True, "results": [res]})
                else:
                    res = sync_all_mailboxes(ctx.db, ctx.settings)
                    self._send_json(200, {"ok": True, "results": res})
                return

            if path == "/api/ingest/email":
                subject = str(body.get("subject") or "").strip()
                email_body = str(body.get("body") or "").strip()
                if not subject and not email_body:
                    self._send_error(400, "At least one of subject or body is required")
                    return
                owner_type = "joint" if body.get("owner_type") == "joint" else "personal"
                run_judge_arg = body.get("run_judge")
                run_judge_val = bool(run_judge_arg) if run_judge_arg is not None else None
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
                    run_judge=run_judge_val,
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
                now = utc_now()
                with ctx.db.write() as conn:
                    conn.execute(
                        "UPDATE accounts SET name = ?, institution = ?, account_type = ?, owner_type = ?, "
                        "owner_user_id = ?, identifier = ?, currency = ? WHERE id = ?",
                        (name, institution, acct_type, owner_type, owner_user_id, identifier, currency, aid),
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

            m_mb_put = re.fullmatch(r"/api/mailboxes/(\d+)", path)
            if m_mb_put:
                mid = int(m_mb_put.group(1))
                with ctx.db.read() as conn:
                    existing = conn.execute("SELECT * FROM mailboxes WHERE id = ?", (mid,)).fetchone()
                if not existing or (existing["owner_type"] == "personal" and existing["owner_user_id"] != user["id"]):
                    self._send_error(404, "Mailbox not found")
                    return
                subj_f = str(body.get("subject_filter", existing["subject_filter"] or "")).strip()
                body_f = str(body.get("body_filter", existing["body_filter"] or "")).strip()
                if not subj_f and not body_f:
                    self._send_error(400, "Provide at least one filter: Subject filter or Body filter (or both)")
                    return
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

            self._send_error(404, "Not found")

        def do_DELETE(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            user = self._require_user()
            if not user:
                return

            m_txn = re.fullmatch(r"/api/transactions/(\d+)", path)
            if m_txn:
                tid = int(m_txn.group(1))
                with ctx.db.read() as conn:
                    row = conn.execute(
                        "SELECT t.id, t.owner_user_id, a.owner_type FROM transactions t JOIN accounts a ON a.id = t.account_id WHERE t.id = ?",
                        (tid,),
                    ).fetchone()
                if not row or (row["owner_type"] == "personal" and row["owner_user_id"] != user["id"]):
                    self._send_error(404, "Transaction not found")
                    return
                with ctx.db.write() as conn:
                    conn.execute("DELETE FROM transactions WHERE id = ?", (tid,))
                self._send_json(200, {"ok": True})
                return

            m_mb = re.fullmatch(r"/api/mailboxes/(\d+)", path)
            if m_mb:
                mid = int(m_mb.group(1))
                with ctx.db.read() as conn:
                    row = conn.execute("SELECT * FROM mailboxes WHERE id = ?", (mid,)).fetchone()
                if not row or (row["owner_type"] == "personal" and row["owner_user_id"] != user["id"]):
                    self._send_error(404, "Mailbox not found")
                    return
                with ctx.db.write() as conn:
                    conn.execute("DELETE FROM mailboxes WHERE id = ?", (mid,))
                self._send_json(200, {"ok": True})
                return

            m_rule_del = re.fullmatch(r"/api/regex-rules/(\d+)", path)
            if m_rule_del:
                with ctx.db.write() as conn:
                    conn.execute("DELETE FROM regex_rules WHERE id = ?", (int(m_rule_del.group(1)),))
                self._send_json(200, {"ok": True})
                return

            self._send_error(404, "Not found")

    return Handler


def create_server(db: Database, settings: Settings) -> ThreadingHTTPServer:
    ctx = AppContext(db, settings)
    handler = make_handler(ctx)
    return ThreadingHTTPServer((settings.host, settings.port), handler)
