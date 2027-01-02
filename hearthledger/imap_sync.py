from __future__ import annotations

import email
import hashlib
import imaplib
import json
import logging
import os
import threading
from email.header import decode_header
from email.message import Message
from email.utils import parsedate_to_datetime
from typing import Any

from .billing import evaluate_autopay_bill, format_money, match_all_pending_bills, match_transaction_to_bills
from .config import Settings
from .db import Database, local_today, utc_now
from .examples import (
    find_matching_examples,
    format_account_context,
    upsert_example,
    validate_and_normalize_example_json,
)
from .rules import (
    load_enabled_rules,
    record_rule_hit,
    verify_and_save_learned_rule,
)
from .llm import (
    parse_email_with_openrouter,
    synthesize_regex_rule_with_openrouter,
)
from .notifier import deliver_user_alert
from .templates import find_best_template, record_template_outcome, upsert_template_rule
from .timeline import correlate_single_transaction, get_local_tz, parse_iso_timestamp
from .transfers import apply_counterparty_transfer_check, reconcile_internal_transfers
from .parser import (
    AMT_RE,
    ParseResult,
    ParsedTransaction,
    _extract_account_id,
    compute_bill_dedup_hash,
    compute_txn_dedup_hash,
    email_matches_filters,
    extract_available_balance,
    guess_category,
    parse_amount,
    parse_email_regex,
    parse_time,
    strip_html,
)

logger = logging.getLogger(__name__)
_MAILBOX_LOCKS: dict[int, threading.Lock] = {}
_MAILBOX_LOCKS_GUARD = threading.Lock()
_IMAP_MONTHS = ("", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _imap_since_date(iso_date: str) -> str:
    """Convert YYYY-MM-DD -> IMAP DD-Mon-YYYY without relying on OS locale."""
    try:
        parts = (iso_date or "").strip().split("-")
        if len(parts) != 3:
            return ""
        y, m, d = int(parts[0]), int(parts[1]), int(parts[2])
        if 1 <= m <= 12 and 1 <= d <= 31:
            return f"{d:02d}-{_IMAP_MONTHS[m]}-{y:04d}"
    except ValueError:
        pass
    return ""


def _get_mailbox_lock(mailbox_id: int) -> threading.Lock:
    with _MAILBOX_LOCKS_GUARD:
        lock = _MAILBOX_LOCKS.get(mailbox_id)
        if lock is None:
            lock = threading.Lock()
            _MAILBOX_LOCKS[mailbox_id] = lock
        return lock


def _decode_mime(value: str | None) -> str:
    if not value:
        return ""
    parts = decode_header(value)
    out: list[str] = []
    for chunk, charset in parts:
        if isinstance(chunk, bytes):
            try:
                out.append(chunk.decode(charset or "utf-8", errors="replace"))
            except LookupError:
                out.append(chunk.decode("utf-8", errors="replace"))
        else:
            out.append(chunk)
    return "".join(out).strip()


def extract_email_text(msg: Message) -> str:
    plain_parts: list[str] = []
    html_parts: list[str] = []
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            disp = str(part.get("Content-Disposition") or "").lower()
            if "attachment" in disp:
                continue
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except LookupError:
                decoded = payload.decode("utf-8", errors="replace")
            if ctype == "text/plain":
                plain_parts.append(decoded)
            elif ctype == "text/html":
                html_parts.append(decoded)
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except LookupError:
                decoded = payload.decode("utf-8", errors="replace")
            if msg.get_content_type() == "text/html":
                html_parts.append(decoded)
            else:
                plain_parts.append(decoded)

    if plain_parts:
        return "\n".join(plain_parts).strip()
    if html_parts:
        return strip_html("\n".join(html_parts))
    return ""


def _lookup_card_alias_account(
    db: Database,
    ident_low: str,
    default_owner_type: str,
    default_owner_user_id: int | None,
) -> dict[str, Any] | None:
    if not ident_low:
        return None
    with db.read() as conn:
        if default_owner_type == "joint":
            row = conn.execute(
                """
                SELECT a.*
                FROM card_aliases ca
                JOIN accounts a ON a.id = ca.account_id
                WHERE LOWER(ca.identifier) = ? AND ca.account_id IS NOT NULL AND a.is_active = 1
                ORDER BY ca.id DESC LIMIT 1
                """,
                (ident_low,),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT a.*
                FROM card_aliases ca
                JOIN accounts a ON a.id = ca.account_id
                WHERE LOWER(ca.identifier) = ? AND ca.account_id IS NOT NULL AND a.is_active = 1
                  AND (ca.is_shared = 1 OR ca.owner_user_id = ?)
                  AND (a.owner_type = 'joint' OR a.owner_user_id = ?)
                ORDER BY CASE WHEN ca.owner_user_id = ? THEN 0 ELSE 1 END, ca.id DESC LIMIT 1
                """,
                (ident_low, default_owner_user_id, default_owner_user_id, default_owner_user_id),
            ).fetchone()
    return dict(row) if row else None


def _record_unseen_card_alias(
    db: Database,
    identifier: str,
    institution: str,
    sample_merchant: str,
    sample_subject: str,
    owner_user_id: int | None,
    owner_type: str,
) -> None:
    ident = (identifier or "").strip().upper()
    if len(ident) < 4 or not ident[-4:].isdigit():
        return
    ident4 = ident[-4:]
    is_shared = 1 if owner_type == "joint" else 0
    eff_uid = None if is_shared else owner_user_id
    alias_key = f"{ident4}|{eff_uid or 0}|{is_shared}"
    now = utc_now()
    with db.write() as conn:
        existing = conn.execute(
            "SELECT id FROM card_aliases WHERE alias_key = ?",
            (alias_key,),
        ).fetchone()
        if existing:
            conn.execute(
                "UPDATE card_aliases SET last_seen_at = ?, "
                "institution = CASE WHEN institution = '' THEN ? ELSE institution END, "
                "sample_merchant = CASE WHEN sample_merchant = '' THEN ? ELSE sample_merchant END, "
                "sample_subject = CASE WHEN sample_subject = '' THEN ? ELSE sample_subject END "
                "WHERE id = ?",
                (now, (institution or "")[:60], (sample_merchant or "")[:80], (sample_subject or "")[:120], existing["id"]),
            )
        else:
            conn.execute(
                "INSERT OR IGNORE INTO card_aliases("
                "alias_key, identifier, account_id, institution, sample_merchant, sample_subject, "
                "owner_user_id, is_shared, first_seen_at, last_seen_at"
                ") VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?, ?)",
                (
                    alias_key,
                    ident4,
                    (institution or "")[:60],
                    (sample_merchant or "")[:80],
                    (sample_subject or "")[:120],
                    eff_uid,
                    is_shared,
                    now,
                    now,
                ),
            )


def _resolve_account_for_email(
    db: Database,
    mailbox: dict[str, Any] | None,
    account_identifier: str,
    institution: str,
    default_owner_user_id: int | None,
    default_owner_type: str,
    currency: str,
    hint_account_type: str = "bank",
    sample_merchant: str = "",
    sample_subject: str = "",
) -> dict[str, Any]:
    """Match an incoming parsed email to an existing account, or auto-create a fallback.

    When a mailbox is marked 'joint' (e.g. one shared inbox receiving cards for USER1, USER2,
    and JOINT), exact last-4 identifier matching checks ALL active accounts so `1234` routes
    to Card A (USER1), `2345` to Card B (USER2), and `9012` to Joint automatically.
    Also checks user-linked `card_aliases` and records unseen 4-digit cards for manual linking.
    """
    with db.read() as conn:
        if default_owner_type == "joint":
            all_accounts = conn.execute(
                "SELECT * FROM accounts WHERE is_active = 1"
            ).fetchall()
            acct_list = [dict(a) for a in all_accounts]
            # 1. Exact last-4 identifier match across ALL accounts (USER1, USER2, JOINT)
            if account_identifier:
                ident = account_identifier.lower()
                for a in acct_list:
                    if a.get("identifier") and a["identifier"].lower() == ident:
                        return a
            # Restrict non-identifier fallbacks to joint accounts only
            acct_list = [a for a in acct_list if a["owner_type"] == "joint"]
        else:
            accounts = conn.execute(
                "SELECT * FROM accounts WHERE is_active = 1 AND (owner_user_id = ? OR owner_type = 'joint')",
                (default_owner_user_id,),
            ).fetchall()
            acct_list = [dict(a) for a in accounts]
            # 1. Exact identifier (last 4 digits) match
            if account_identifier:
                ident = account_identifier.lower()
                for a in acct_list:
                    if a.get("identifier") and a["identifier"].lower() == ident:
                        return a

    # 1b. Check user-linked card aliases (virtual/tokenized cards mapped to an existing account)
    if account_identifier:
        ident_low = account_identifier.strip().lower()
        aliased = _lookup_card_alias_account(db, ident_low, default_owner_type, default_owner_user_id)
        if aliased:
            return aliased
        # Unseen 4-digit card/account identifier — record for user linking in Accounts tab
        _record_unseen_card_alias(
            db,
            account_identifier,
            institution,
            sample_merchant,
            sample_subject,
            default_owner_user_id,
            default_owner_type,
        )

    # 2. Institution name match (prefers personal when personal mailbox)
    if institution:
        inst_low = institution.lower()
        ranked = sorted(acct_list, key=lambda x: 0 if x["owner_type"] == default_owner_type else 1)
        for a in ranked:
            if a.get("institution") and inst_low in a["institution"].lower():
                return a
            if inst_low in (a.get("name") or "").lower():
                return a

    # 3. Mailbox default account
    if mailbox and mailbox.get("default_account_id"):
        for a in acct_list:
            if a["id"] == mailbox["default_account_id"]:
                return a

    # 4. First account belonging to the same owner_type
    for a in acct_list:
        if a["owner_type"] == default_owner_type:
            return a

    # 5. Auto-create a clean account so no transaction is silently dropped
    now = utc_now()
    name_parts = [institution or ("Card" if hint_account_type == "credit_card" else "Email Account")]
    if account_identifier:
        name_parts.append(account_identifier)
    acct_name = " ".join(name_parts)
    acct_type = hint_account_type if hint_account_type in ("bank", "credit_card", "investment", "wallet") else "bank"
    with db.write() as conn:
        cur = conn.execute(
            "INSERT INTO accounts(name, institution, account_type, owner_type, owner_user_id, identifier, currency, is_active, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)",
            (
                acct_name,
                institution or "",
                acct_type,
                default_owner_type,
                None if default_owner_type == "joint" else default_owner_user_id,
                account_identifier or "",
                currency,
                now,
            ),
        )
        new_id = cur.lastrowid
        row = conn.execute("SELECT * FROM accounts WHERE id = ?", (new_id,)).fetchone()
        return dict(row)


def _find_candidate_account(
    db: Database,
    mailbox: dict[str, Any] | None,
    account_identifier: str,
    owner_type: str,
    owner_user_id: int | None,
) -> dict[str, Any] | None:
    """Read-only lookup of the likely target account to supply balance/limit context to LLM."""
    with db.read() as conn:
        if owner_type == "joint":
            rows = [dict(r) for r in conn.execute("SELECT * FROM accounts WHERE is_active = 1").fetchall()]
        else:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM accounts WHERE is_active = 1 AND (owner_user_id = ? OR owner_type = 'joint')",
                    (owner_user_id,),
                ).fetchall()
            ]
    if account_identifier:
        ident = account_identifier.strip().lower()[-4:]
        for a in rows:
            a_id = (a.get("identifier") or "").strip().lower()
            if a_id and a_id == ident:
                return a
        aliased = _lookup_card_alias_account(db, ident, owner_type, owner_user_id)
        if aliased:
            return aliased
    if mailbox and mailbox.get("default_account_id"):
        for a in rows:
            if a["id"] == mailbox["default_account_id"]:
                return a
    return None


def _resolve_txn_timestamp(
    txn_date: str,
    body_text: str,
    received_at: str,
    llm_time: str = "",
) -> tuple[str, int | None, str, str]:
    """Resolve full UTC transaction timestamp.

    Priority:
    1. Explicit time in email body (e.g. `29-12-26, 10:33:14 IST`).
    2. Exact email `Date` header timestamp (`received_at`, including seconds & tz offset).
    3. LLM-extracted `txn_time` fallback.
    4. Date-only fallback (`txn_date` at 00:00 local).

    Returns (utc_iso_str, utc_epoch_int, local_hhmm, source).
    """
    from datetime import datetime as _dt, timezone as _tz

    local_tz = get_local_tz()
    header_parsed = parse_iso_timestamp(received_at) if received_at else None

    # 1. Explicit timestamp in the email body (regex preserves seconds when present)
    body_hhmm = parse_time(body_text or "")
    if body_hhmm and txn_date:
        # Use timezone offset from header when available, else local tz
        tz_info = local_tz
        if received_at:
            try:
                dt_h = parsedate_to_datetime(received_at)
                if dt_h.tzinfo is not None:
                    tz_info = dt_h.tzinfo
            except Exception:
                try:
                    iso_h = received_at[:-1] + "+00:00" if received_at.endswith("Z") else received_at
                    dt_h = _dt.fromisoformat(iso_h)
                    if dt_h.tzinfo is not None:
                        tz_info = dt_h.tzinfo
                except Exception:
                    pass
        try:
            dt_b = _dt.fromisoformat(f"{txn_date}T{body_hhmm}:00").replace(tzinfo=tz_info)
            utc_dt = dt_b.astimezone(_tz.utc)
            return (
                utc_dt.isoformat(timespec="seconds"),
                int(utc_dt.timestamp()),
                dt_b.astimezone(local_tz).strftime("%H:%M"),
                "body",
            )
        except ValueError:
            pass

    # 2. Exact IMAP email Date header (`received_at`)
    if header_parsed:
        utc_iso, ep = header_parsed
        local_hhmm = _dt.fromtimestamp(ep, tz=local_tz).strftime("%H:%M")
        return (utc_iso, ep, local_hhmm, "email_header")

    # 3. LLM-supplied HH:MM fallback
    if llm_time and txn_date:
        try:
            hhmm = llm_time.strip()[:5]
            dt_l = _dt.fromisoformat(f"{txn_date}T{hhmm}:00").replace(tzinfo=local_tz)
            utc_dt = dt_l.astimezone(_tz.utc)
            return (
                utc_dt.isoformat(timespec="seconds"),
                int(utc_dt.timestamp()),
                hhmm,
                "llm",
            )
        except ValueError:
            pass

    # 4. Date-only fallback
    if txn_date:
        try:
            dt_d = _dt.fromisoformat(f"{txn_date}T00:00:00").replace(tzinfo=local_tz)
            utc_dt = dt_d.astimezone(_tz.utc)
            return (utc_dt.isoformat(timespec="seconds"), int(utc_dt.timestamp()), "", "date_only")
        except ValueError:
            pass
    return ("", None, "", "unknown")


def _find_previous_balance_for_txn(
    db: Database,
    account: dict[str, Any] | None,
    target_epoch: int | None,
    exclude_txn_id: int | None = None,
) -> tuple[float | None, str, int | None]:
    """Find the chronologically preceding balance snapshot strictly earlier than target_epoch.

    Returns (prev_balance, prev_ts_utc_iso, prev_epoch). Never compares against a future txn!
    """
    if not account or target_epoch is None:
        return (None, "", None)

    acct_id = int(account["id"])
    with db.read() as conn:
        rows = conn.execute(
            """
            SELECT t.id, t.txn_date, t.txn_time, t.txn_ts, t.available_balance, e.received_at
            FROM transactions t
            LEFT JOIN email_logs e ON e.id = t.raw_email_id
            WHERE t.account_id = ? AND t.available_balance IS NOT NULL
            ORDER BY t.id DESC
            LIMIT 200
            """,
            (acct_id,),
        ).fetchall()

    best_bal: float | None = None
    best_iso = ""
    best_ep: int | None = None
    for r in rows:
        if exclude_txn_id is not None and int(r["id"]) == int(exclude_txn_id):
            continue
        ts_raw = (r["txn_ts"] or "").strip() or (r["received_at"] or "").strip()
        ep: int | None = None
        iso_str = ""
        if ts_raw:
            parsed = parse_iso_timestamp(ts_raw)
            if parsed:
                iso_str, ep = parsed
        if ep is None and r["txn_date"]:
            hhmm = (r["txn_time"] or "00:00").strip()[:5] or "00:00"
            parsed = parse_iso_timestamp(f"{r['txn_date']}T{hhmm}:00")
            if parsed:
                iso_str, ep = parsed
        if ep is None or ep >= target_epoch:
            continue
        if best_ep is None or ep > best_ep:
            best_ep = ep
            best_bal = float(r["available_balance"])
            best_iso = iso_str

    if best_bal is not None:
        return (best_bal, best_iso, best_ep)

    # Fallback to manually configured / stored account current_balance ONLY if strictly older in UTC epoch
    acct_bal = account.get("current_balance")
    acct_ts = (account.get("balance_updated_at") or "").strip()
    if acct_bal is not None:
        if not acct_ts:
            return (float(acct_bal), "", None)
        parsed = parse_iso_timestamp(acct_ts)
        if parsed and parsed[1] < target_epoch:
            return (float(acct_bal), parsed[0], parsed[1])
    return (None, "", None)


def _compute_balance_delta(account_type: str, direction: str, category_type: str, amount: float, transfer_kind: str = "") -> float:
    """Compute signed delta to apply to accounts.current_balance (or credit card available limit).

    - Credit card: credits, refunds, and bill_payments INCREASE available limit (+amount);
      expense debits DECREASE available limit (-amount).
    - Bank/wallet/investment: credits INCREASE balance (+amount); debits DECREASE balance (-amount).
    """
    amt = round(float(amount or 0.0), 2)
    if amt <= 0:
        return 0.0
    if (account_type or "bank") == "credit_card":
        if direction == "credit" or category_type == "bill_payment" or transfer_kind == "card_payment":
            return amt
        if direction == "debit" and category_type == "expense":
            return -amt
        return 0.0
    return amt if direction == "credit" else -amt


def _date_or_ts_to_utc_iso(txn_date: str = "", txn_time: str = "", txn_ts: str = "") -> str:
    """Convert a transaction's explicit timestamp or local date/time into a UTC ISO string."""
    if txn_ts:
        parsed = parse_iso_timestamp(txn_ts)
        if parsed:
            return parsed[0]
    d = (txn_date or "").strip()[:10]
    if not d:
        return ""
    hhmm = (txn_time or "").strip()[:5]
    raw = f"{d}T{hhmm}:00" if hhmm else f"{d}T00:00:00"
    parsed = parse_iso_timestamp(raw)
    return parsed[0] if parsed else ""


def _advance_balance_updated_at(existing_ts: str | None, candidate_ts: str | None) -> str | None:
    """Advance balance_updated_at only when candidate_ts is chronologically >= existing_ts."""
    cand_raw = (candidate_ts or "").strip()
    ex_raw = (existing_ts or "").strip()
    if not cand_raw:
        return ex_raw or None
    cand = parse_iso_timestamp(cand_raw)
    if not cand:
        return ex_raw or None
    if not ex_raw:
        return cand[0]
    ex = parse_iso_timestamp(ex_raw)
    if not ex or cand[1] >= ex[1]:
        return cand[0]
    return ex_raw


def _revert_txn_balance_delta(
    conn: Any,
    account_id: int,
    old_balance_delta: float | None,
    available_balance: float | None = None,
) -> float | None:
    """Revert a previously applied transaction delta from accounts.current_balance."""
    if old_balance_delta is None or available_balance is not None:
        return None
    old_d = float(old_balance_delta)
    if abs(old_d) <= 0.001:
        return None
    acct = conn.execute(
        "SELECT current_balance FROM accounts WHERE id = ?",
        (int(account_id),),
    ).fetchone()
    if not acct or acct["current_balance"] is None:
        return None
    new_bal = round(float(acct["current_balance"]) - old_d, 2)
    conn.execute(
        "UPDATE accounts SET current_balance = ? WHERE id = ?",
        (new_bal, int(account_id)),
    )
    return new_bal


def _reconcile_txn_balance_change(
    conn: Any,
    account_id: int,
    *,
    old_balance_delta: float | None,
    available_balance: float | None,
    new_direction: str,
    new_category_type: str,
    new_amount: float,
    new_transfer_kind: str = "",
    txn_ts: str = "",
    txn_date: str = "",
    txn_time: str = "",
    allow_initial_apply: bool = False,
) -> float | None:
    """Atomically adjust accounts.current_balance when an existing transaction changes.

    Returns the updated balance_delta value to persist on the transaction row.
    """
    if available_balance is not None:
        return old_balance_delta
    acct = conn.execute(
        "SELECT account_type, current_balance, balance_updated_at FROM accounts WHERE id = ?",
        (int(account_id),),
    ).fetchone()
    if not acct or acct["current_balance"] is None:
        return old_balance_delta
    new_delta = _compute_balance_delta(
        acct["account_type"] or "bank",
        new_direction,
        new_category_type,
        new_amount,
        new_transfer_kind,
    )
    cur_bal = float(acct["current_balance"])
    if old_balance_delta is not None:
        net_change = round(new_delta - float(old_balance_delta), 2)
        if abs(net_change) > 0.001:
            conn.execute(
                "UPDATE accounts SET current_balance = ? WHERE id = ?",
                (round(cur_bal + net_change, 2), int(account_id)),
            )
        return new_delta
    if not allow_initial_apply or abs(new_delta) <= 0.001:
        return None
    cand_iso = _date_or_ts_to_utc_iso(txn_date, txn_time, txn_ts)
    acct_ts = (acct["balance_updated_at"] or "").strip()
    acct_ep = parse_iso_timestamp(acct_ts)[1] if acct_ts else None
    cand_ep = parse_iso_timestamp(cand_iso)[1] if cand_iso else None
    if acct_ep is not None and (cand_ep is None or cand_ep < acct_ep):
        return None
    new_ts = _advance_balance_updated_at(acct_ts, cand_iso)
    conn.execute(
        "UPDATE accounts SET current_balance = ?, balance_updated_at = ? WHERE id = ?",
        (round(cur_bal + new_delta, 2), new_ts, int(account_id)),
    )
    return new_delta


def _correlate_balance_and_update_account(
    db: Database,
    account: dict[str, Any],
    txn: ParsedTransaction,
    txn_ts_iso: str,
    txn_epoch: int | None,
    exclude_txn_id: int | None = None,
    old_balance_delta: float | None = None,
) -> dict[str, Any]:
    """Verify direction ONLY via exact arithmetic balance match against the preceding timestamped snapshot.

    - When email reports `available_balance`: sets `accounts.current_balance = available_balance`
      only if this email's UTC epoch >= `balance_updated_at`.
    - When email omits `available_balance`: applies signed delta (+credit / -debit, or +payment / -spend
      for credit cards) to `accounts.current_balance` if known and chronologically >= `balance_updated_at`.
      Subtracts `old_balance_delta` first when reprocessing so repeated runs are idempotent.
    """
    info: dict[str, Any] = {
        "direction_corrected": False,
        "balance_updated": False,
        "match_type": "none",
        "applied_delta": None,
    }
    acct_ts = (account.get("balance_updated_at") or "").strip()
    acct_ep = parse_iso_timestamp(acct_ts)[1] if acct_ts else None
    is_latest = (acct_ep is None) or (txn_epoch is not None and txn_epoch >= acct_ep)
    avail = txn.available_balance

    if avail is None:
        # No balance printed in email -> apply signed delta if account has a tracked balance/available limit
        cur_bal = account.get("current_balance")
        if cur_bal is None:
            return info
        new_delta = _compute_balance_delta(
            account.get("account_type") or "bank",
            txn.direction,
            txn.category_type,
            txn.amount,
        )
        prev_delta = float(old_balance_delta) if old_balance_delta is not None else 0.0
        # If reprocessing an already-delta-applied row, apply only the net difference
        if old_balance_delta is not None:
            net_change = round(new_delta - prev_delta, 2)
            if abs(net_change) > 0.001:
                updated_bal = round(float(cur_bal) + net_change, 2)
                with db.write() as conn:
                    conn.execute(
                        "UPDATE accounts SET current_balance = ? WHERE id = ?",
                        (updated_bal, int(account["id"])),
                    )
                account["current_balance"] = updated_bal
                info["balance_updated"] = True
                info["applied_delta"] = new_delta
                info["reason"] = f"Adjusted balance by {net_change:+.2f} -> {updated_bal:.2f}"
            else:
                info["applied_delta"] = new_delta
            return info
        if is_latest and abs(new_delta) > 0.001:
            updated_bal = round(float(cur_bal) + new_delta, 2)
            new_ts = txn_ts_iso if txn_ts_iso else utc_now()
            with db.write() as conn:
                conn.execute(
                    "UPDATE accounts SET current_balance = ?, balance_updated_at = ? WHERE id = ?",
                    (updated_bal, new_ts, int(account["id"])),
                )
            account["current_balance"] = updated_bal
            account["balance_updated_at"] = new_ts
            info["balance_updated"] = True
            info["applied_delta"] = new_delta
            label = "available limit" if (account.get("account_type") or "bank") == "credit_card" else "balance"
            info["reason"] = f"Updated {label} by {new_delta:+.2f} -> {updated_bal:.2f}"
        return info

    prev_bal, prev_iso, _prev_ep = _find_previous_balance_for_txn(
        db, account, txn_epoch, exclude_txn_id=exclude_txn_id
    )

    if prev_bal is not None and (account.get("account_type") or "bank") != "credit_card":
        prev_f = float(prev_bal)
        avail_f = float(avail)
        amt_f = float(txn.amount)
        info["previous_balance"] = round(prev_f, 2)
        info["previous_balance_at"] = prev_iso
        info["available_balance"] = round(avail_f, 2)

        if abs((prev_f - amt_f) - avail_f) <= 1.0:
            info["match_type"] = "exact_debit_match"
            if txn.direction == "credit":
                txn.direction = "debit"
                if txn.category_type in ("income", "credit"):
                    txn.category_type = "expense"
                    txn.category = guess_category(txn.merchant, "expense")
                info["direction_corrected"] = True
                info["reason"] = f"Exact debit match: {prev_f:.2f} - {amt_f:.2f} = {avail_f:.2f}"
                logger.info("balance_direction_fix acct=%s %s", account.get("name"), info["reason"])
        elif abs((prev_f + amt_f) - avail_f) <= 1.0:
            info["match_type"] = "exact_credit_match"
            if txn.direction == "debit":
                txn.direction = "credit"
                if txn.category_type == "expense":
                    txn.category_type = "credit"
                    txn.category = "Credit"
                info["direction_corrected"] = True
                info["reason"] = f"Exact credit match: {prev_f:.2f} + {amt_f:.2f} = {avail_f:.2f}"
                logger.info("balance_direction_fix acct=%s %s", account.get("name"), info["reason"])
        elif abs(avail_f - prev_f) > 0.01:
            # Do NOT blindly flip direction when the math doesn't match (could be missing/out-of-order txn)
            info["match_type"] = "mismatch"
            info["reason"] = f"Balance delta mismatch ({prev_f:.2f} ± {amt_f:.2f} != {avail_f:.2f}); kept {txn.direction}"
            logger.info("balance_mismatch acct=%s %s", account.get("name"), info["reason"])

    # Update account's latest current_balance strictly by UTC epoch
    if is_latest:
        new_ts = txn_ts_iso if txn_ts_iso else utc_now()
        with db.write() as conn:
            conn.execute(
                "UPDATE accounts SET current_balance = ?, balance_updated_at = ? WHERE id = ?",
                (round(float(avail), 2), new_ts, int(account["id"])),
            )
        account["current_balance"] = round(float(avail), 2)
        account["balance_updated_at"] = new_ts
        info["balance_updated"] = True
    return info


def process_email_message(
    db: Database,
    settings: Settings,
    sender: str,
    subject: str,
    body: str,
    received_at: str = "",
    message_id: str = "",
    mailbox: dict[str, Any] | None = None,
    imap_uid: int | None = None,
    owner_type: str | None = None,
    owner_user_id: int | None = None,
    dry_run: bool = False,
    use_llm_fallback: bool = True,
    learn_regex: bool = True,
) -> dict[str, Any]:
    """Run full ingestion pipeline:

    1. Deduplicate by Message-ID.
    2. Try learned regex rules (from `regex_rules`) then built-in regex templates.
    3. If regex misses and LLM fallback is configured, fall back to LLM AND ask LLM to
       synthesize a reusable verified Python regex rule for future emails.
    """
    fallback_date = received_at[:10] if received_at else None
    clean_body = strip_html(body)
    body_preview = clean_body[:2500]
    raw_body_store = clean_body[:16000]
    msg_id = message_id.strip() or hashlib.sha256(
        f"{sender}|{subject}|{received_at}|{clean_body[:200]}".encode("utf-8")
    ).hexdigest()

    # Ignore emails received before EMAIL_START_DATE (default 2026-12-01)
    start_date = (settings.email_start_date or "").strip()
    if not dry_run and start_date and fallback_date and fallback_date < start_date:
        logger.info(
            "email_parse mailbox=%s email_ts=%s subject=%r status=skipped reason=before_start_date(%s)",
            mailbox.get("label") if mailbox else (owner_type or "manual"),
            received_at or fallback_date,
            subject[:160],
            start_date,
        )
        return {"status": "skipped", "reason": f"before_start_date:{start_date}"}

    if not dry_run:
        with db.read() as conn:
            dup = conn.execute(
                "SELECT id, status FROM email_logs WHERE message_id = ?", (msg_id,)
            ).fetchone()
            if dup:
                logger.info(
                    "email_parse mailbox=%s email_ts=%s subject=%r status=duplicate prev_status=%s log_id=%s",
                    mailbox.get("label") if mailbox else (owner_type or "manual"),
                    received_at or fallback_date or "unknown",
                    subject[:160],
                    dup["status"],
                    dup["id"],
                )
                return {"status": "duplicate", "email_log_id": dup["id"], "previous_status": dup["status"]}

    # Sender-specific few-shot examples & account balance context for LLM
    active_model = db.get_setting("openrouter_model", "").strip() or settings.openrouter_model
    eff_owner_type = owner_type or (mailbox["owner_type"] if mailbox else "personal")
    eff_owner_user_id = (
        None
        if eff_owner_type == "joint"
        else (owner_user_id if owner_user_id is not None else (mailbox.get("owner_user_id") if mailbox else None))
    )
    few_shot_examples = find_matching_examples(db, sender, subject)
    example_matched_id: int | None = int(few_shot_examples[0]["id"]) if few_shot_examples else None
    hint_acct_id = _extract_account_id(f"{subject}\n{clean_body}")
    hint_avail_bal = extract_available_balance(f"{subject}\n{clean_body}")
    hint_amt_m = AMT_RE.search(f"{subject}\n{clean_body}")
    hint_amt = parse_amount(hint_amt_m.group(1)) if hint_amt_m else None
    candidate_acct = _find_candidate_account(db, mailbox, hint_acct_id, eff_owner_type, eff_owner_user_id)
    hint_ts_iso, hint_ep, _, hint_ts_src = _resolve_txn_timestamp(
        fallback_date or "",
        clean_body,
        received_at,
    )
    prev_bal_ctx, prev_iso_ctx, _ = _find_previous_balance_for_txn(db, candidate_acct, hint_ep)
    account_context = format_account_context(
        candidate_acct,
        email_amount=hint_amt,
        email_available_balance=hint_avail_bal,
        prev_balance_override=prev_bal_ctx,
        prev_balance_label=prev_iso_ctx,
        use_account_balance=False,
    )
    if hint_ts_iso:
        account_context = (f"{account_context}\n" if account_context else "") + f"Email/transaction timestamp (UTC): {hint_ts_iso} ({hint_ts_src})"

    learned_rule_info: dict[str, Any] | None = None
    matched_rule_id: int | None = None
    needs_review = 0
    review_reason = ""

    # Decide extraction order: LLM-first by default (for dedicated extractor models like NuExtract3),
    # with automatic regex fallback when LLM fails, returns unknown, or is disabled.
    llm_fallback_on = db.get_setting("llm_fallback_enabled", "1").strip() not in ("0", "false", "no")
    llm_default_on = db.get_setting("llm_default_extractor", "1").strip() not in ("0", "false", "no")
    llm_ready = bool(use_llm_fallback and llm_fallback_on and settings.openrouter_api_key)

    def _run_regex() -> tuple[ParseResult, int | None]:
        matched_template, _ = find_best_template(db, sender, subject, clean_body)
        learned_rules = load_enabled_rules(db)
        if matched_template and matched_template.get("regex_rule_id"):
            pref_id = int(matched_template["regex_rule_id"])
            learned_rules.sort(key=lambda r: 0 if int(r["id"]) == pref_id else 1)
        rx_res = parse_email_regex(
            sender,
            subject,
            clean_body,
            fallback_date=fallback_date,
            default_currency=settings.default_currency,
            learned_rules=learned_rules,
        )
        return rx_res, rx_res.extra.get("matched_rule_id")

    if llm_ready and llm_default_on:
        # Path 1 (default): LLM primary extractor -> fall back to regex if LLM errors or returns unknown
        try:
            llm_res = parse_email_with_openrouter(
                sender,
                subject,
                clean_body,
                settings,
                fallback_date=fallback_date,
                model_override=active_model,
                few_shot_examples=few_shot_examples,
                account_context=account_context,
            )
        except Exception as exc:
            logger.warning("llm_primary_failed fallback=regex error=%s", exc)
            llm_res = ParseResult(kind="unknown", parse_method="llm", reason=f"llm_error:{exc}")

        if llm_res.kind != "unknown":
            result = llm_res
            if not few_shot_examples and result.kind in ("transaction", "bill"):
                needs_review = 1
                review_reason = "no_few_shot_example"
        else:
            rx_res, matched_rule_id = _run_regex()
            if rx_res.kind != "unknown":
                result = rx_res
                if not dry_run and matched_rule_id:
                    record_rule_hit(db, matched_rule_id)
            else:
                result = llm_res
    else:
        # Path 2 (regex-first fallback mode): Regex -> LLM fallback + auto-synthesize reusable regex rule
        result, matched_rule_id = _run_regex()
        if result.transaction is not None and result.transaction.amount and not hint_amt:
            hint_amt = result.transaction.amount
        if result.kind == "unknown" and llm_ready:
            llm_res = parse_email_with_openrouter(
                sender,
                subject,
                clean_body,
                settings,
                fallback_date=fallback_date,
                model_override=active_model,
                few_shot_examples=few_shot_examples,
                account_context=account_context,
            )
            result = llm_res
            if not few_shot_examples and result.kind in ("transaction", "bill", "unknown"):
                needs_review = 1
                review_reason = "no_few_shot_example"
            if learn_regex and not dry_run and result.kind in ("transaction", "bill"):
                cand_rule, synth_model, synth_tokens = synthesize_regex_rule_with_openrouter(
                    sender, subject, clean_body, result, settings, model_override=active_model
                )
                result.llm_tokens += synth_tokens
                if synth_model and not result.llm_model:
                    result.llm_model = synth_model
                if cand_rule:
                    learned_rule_info = verify_and_save_learned_rule(
                        db, cand_rule, sender, subject, clean_body, fallback_date, settings.default_currency, result
                    )
                    if learned_rule_info:
                        upsert_template_rule(db, sender, subject, clean_body, int(learned_rule_info["id"]), verdict="pass")
        elif not dry_run and matched_rule_id:
            record_rule_hit(db, matched_rule_id)

    if result.kind == "unknown" and not few_shot_examples:
        needs_review = 1
        review_reason = review_reason or "no_few_shot_example"

    parsed_payload: dict[str, Any] = {"kind": result.kind}
    if result.transaction:
        parsed_payload["transaction"] = result.transaction.__dict__
    if result.bill:
        parsed_payload["bill"] = result.bill.__dict__
    parsed_json_str = json.dumps(parsed_payload, ensure_ascii=False)

    if dry_run:
        out: dict[str, Any] = {
            "status": f"preview_{result.kind}",
            "kind": result.kind,
            "parse_method": result.parse_method,
            "matched_rule_id": matched_rule_id,
            "rule_name": result.extra.get("rule_name", ""),
            "llm_model": result.llm_model,
            "llm_tokens": result.llm_tokens,
            "reason": result.reason,
            "body_preview": body_preview,
            "learned_rule": learned_rule_info,
        }
        if result.transaction:
            out["transaction"] = result.transaction.__dict__
        if result.bill:
            out["bill"] = result.bill.__dict__
        logger.info(
            "email_parse_preview mailbox=%s email_ts=%s subject=%r kind=%s method=%s rule_id=%s tokens=%s",
            mailbox.get("label") if mailbox else (owner_type or "manual"),
            received_at or fallback_date or "unknown",
            subject[:160],
            result.kind,
            result.parse_method or "none",
            matched_rule_id or "-",
            result.llm_tokens or 0,
        )
        return out

    now = utc_now()
    mailbox_id = mailbox["id"] if mailbox else None

    def _log_email(status: str, detail: str = "") -> int:
        with db.write() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO email_logs(mailbox_id, message_id, imap_uid, sender, subject, body_preview, raw_body, received_at, "
                "status, parse_method, matched_rule_id, parsed_json, llm_model, llm_tokens, "
                "needs_review, review_reason, example_matched_id, detail, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    mailbox_id,
                    msg_id,
                    imap_uid,
                    sender[:160],
                    subject[:200],
                    body_preview,
                    raw_body_store,
                    received_at,
                    status,
                    result.parse_method,
                    matched_rule_id,
                    parsed_json_str[:4000],
                    result.llm_model,
                    result.llm_tokens,
                    needs_review,
                    review_reason,
                    example_matched_id,
                    detail[:300],
                    now,
                ),
            )
            if cur.rowcount == 0:
                existing = conn.execute("SELECT id FROM email_logs WHERE message_id = ?", (msg_id,)).fetchone()
                log_id = int(existing["id"]) if existing else 0
            else:
                log_id = int(cur.lastrowid)
        logger.info(
            "email_parse mailbox=%s email_ts=%s subject=%r status=%s method=%s rule_id=%s tokens=%s detail=%r",
            mailbox.get("label") if mailbox else eff_owner_type,
            received_at or fallback_date or "unknown",
            subject[:160],
            status,
            result.parse_method or "none",
            matched_rule_id or "-",
            result.llm_tokens or 0,
            detail[:120],
        )
        return log_id

    if result.kind == "skip":
        log_id = _log_email("skipped", result.reason)
        return {"status": "skipped", "reason": result.reason, "email_log_id": log_id}

    if result.kind == "unknown" or (not result.transaction and not result.bill):
        log_id = _log_email("failed", result.reason or "unparsed")
        return {"status": "failed", "reason": result.reason, "email_log_id": log_id}

    if result.kind == "transaction" and result.transaction:
        t = result.transaction
        if start_date and t.txn_date and t.txn_date < start_date:
            log_id = _log_email("skipped", f"before_start_date:{start_date} (txn {t.txn_date})")
            return {"status": "skipped", "reason": f"before_start_date:{start_date}", "email_log_id": log_id}
        low_txt = f"{subject} {body}".lower()
        hint_type = (
            "credit_card"
            if "credit card" in low_txt or "card ending" in low_txt
            else ("investment" if t.category_type == "investment" else "bank")
        )
        account = _resolve_account_for_email(
            db, mailbox, t.account_identifier, t.institution, eff_owner_user_id, eff_owner_type, t.currency,
            hint_account_type=hint_type, sample_merchant=t.merchant, sample_subject=subject,
        )
        # Ensure available_balance is captured and resolve full UTC timestamp (body -> email Date header -> LLM)
        if t.available_balance is None:
            t.available_balance = extract_available_balance(clean_body)
        txn_ts_iso, txn_epoch, txn_time_val, _ts_src = _resolve_txn_timestamp(
            t.txn_date, clean_body, received_at, llm_time=t.txn_time or ""
        )
        if _ts_src == "email_header" and txn_epoch is not None:
            from datetime import datetime as _dt

            t.txn_date = _dt.fromtimestamp(txn_epoch, tz=get_local_tz()).strftime("%Y-%m-%d")
        t.txn_time = txn_time_val
        bal_info = _correlate_balance_and_update_account(db, account, t, txn_ts_iso, txn_epoch)
        parsed_payload["transaction"] = t.__dict__
        parsed_json_str = json.dumps(parsed_payload, ensure_ascii=False)

        dedup_hash = compute_txn_dedup_hash(
            account["id"], t.txn_date, t.amount, t.direction, t.merchant, t.reference_id
        )
        with db.read() as conn:
            exists = conn.execute("SELECT id FROM transactions WHERE dedup_hash = ?", (dedup_hash,)).fetchone()
        if exists:
            log_id = _log_email("duplicate", f"Matches transaction #{exists['id']}")
            with db.write() as conn:
                conn.execute("UPDATE email_logs SET linked_txn_id = ? WHERE id = ?", (int(exists["id"]), log_id))
            return {"status": "duplicate", "transaction_id": exists["id"], "email_log_id": log_id}

        log_detail = f"{t.merchant} {t.currency} {t.amount}"
        if bal_info.get("reason"):
            log_detail += f" [{bal_info.get('reason')}]"
        log_id = _log_email("parsed_txn", log_detail)
        is_shared = 1 if account["owner_type"] == "joint" else 0
        split_mode = "joint_covered"
        with db.write() as conn:
            cur = conn.execute(
                "INSERT INTO transactions(account_id, owner_user_id, txn_date, txn_time, txn_ts, amount, currency, "
                "direction, category_type, category, merchant, description, reference_id, dedup_hash, "
                "is_shared, split_mode, home_share_pct, source, parse_method, available_balance, balance_delta, raw_email_id, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 100.0, 'email', ?, ?, ?, ?, ?, ?)",
                (
                    account["id"],
                    account["owner_user_id"],
                    t.txn_date,
                    txn_time_val,
                    txn_ts_iso,
                    t.amount,
                    t.currency,
                    t.direction,
                    t.category_type,
                    t.category,
                    t.merchant,
                    t.description,
                    t.reference_id,
                    dedup_hash,
                    is_shared,
                    split_mode,
                    t.parse_method,
                    t.available_balance,
                    bal_info.get("applied_delta"),
                    log_id,
                    now,
                    now,
                ),
            )
            txn_id = int(cur.lastrowid)
            conn.execute("UPDATE email_logs SET linked_txn_id = ? WHERE id = ?", (txn_id, log_id))

        matched_bills = match_transaction_to_bills(db, txn_id, settings)
        transfer_hit = apply_counterparty_transfer_check(db, txn_id)
        transfer_pairs = reconcile_internal_transfers(db)
        try:
            from .bookkeeping import apply_merchant_rules_to_txn, check_budget_alerts

            apply_merchant_rules_to_txn(db, txn_id)
            check_budget_alerts(db, settings, month=str(t.txn_date)[:7])
        except Exception as exc:
            logger.warning("bookkeeping_post_txn_hook_failed txn=%s err=%s", txn_id, exc)
        loc_hit = None
        if account["owner_user_id"]:
            loc_hit = correlate_single_transaction(db, txn_id, int(account["owner_user_id"]))
        return {
            "status": "parsed_txn",
            "transaction_id": txn_id,
            "account_id": account["id"],
            "is_shared": bool(is_shared),
            "parse_method": result.parse_method,
            "matched_rule_id": matched_rule_id,
            "learned_rule": learned_rule_info,
            "matched_bills": matched_bills,
            "marked_transfer": bool(transfer_hit or any(txn_id in (p["debit_txn_id"], p["credit_txn_id"]) for p in transfer_pairs)),
            "transfer_pairs": transfer_pairs,
            "location": loc_hit,
            "email_log_id": log_id,
        }

    # Bill reminder path
    assert result.bill is not None
    b = result.bill
    account = _resolve_account_for_email(
        db,
        mailbox,
        b.account_identifier,
        b.biller_name,
        eff_owner_user_id,
        eff_owner_type,
        b.currency,
        hint_account_type="credit_card" if b.bill_type == "credit_card" else "bank",
        sample_merchant=b.biller_name,
        sample_subject=subject,
    )
    dedup_hash = compute_bill_dedup_hash(b.biller_name, b.account_identifier, b.due_date, b.total_amount_due)
    with db.read() as conn:
        exists = conn.execute("SELECT id FROM bills WHERE dedup_hash = ?", (dedup_hash,)).fetchone()
    if exists:
        log_id = _log_email("duplicate", f"Matches bill #{exists['id']}")
        return {"status": "duplicate", "bill_id": exists["id"], "email_log_id": log_id}

    # Assign payer: personal account owner, or for joint bill default to configured primary user / first user
    assigned_user_id = account["owner_user_id"]
    if assigned_user_id is None:
        with db.read() as conn:
            default_uid = db.get_setting("default_joint_bill_payer_id", "")
            if default_uid.isdigit():
                assigned_user_id = int(default_uid)
            else:
                first_u = conn.execute("SELECT id FROM users ORDER BY id ASC LIMIT 1").fetchone()
                assigned_user_id = int(first_u["id"]) if first_u else None

    is_shared = 1 if account["owner_type"] == "joint" else 0
    log_id = _log_email("parsed_bill", f"{b.biller_name} total={b.total_amount_due} due={b.due_date}" + (f" autopay={b.autopay_date}" if b.autopay_date else ""))
    with db.write() as conn:
        cur = conn.execute(
            "INSERT INTO bills(account_id, biller_name, bill_type, account_identifier, statement_key, "
            "total_amount_due, minimum_amount_due, paid_amount, currency, due_date, autopay_date, assigned_to_user_id, "
            "is_shared, status, source, parse_method, dedup_hash, raw_email_id, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 0.0, ?, ?, ?, ?, ?, 'pending', 'email', ?, ?, ?, ?, ?)",
            (
                account["id"],
                b.biller_name,
                b.bill_type,
                b.account_identifier,
                b.statement_key,
                b.total_amount_due,
                b.minimum_amount_due,
                b.currency,
                b.due_date,
                b.autopay_date or "",
                assigned_user_id,
                is_shared,
                b.parse_method,
                dedup_hash,
                log_id,
                now,
                now,
            ),
        )
        bill_id = int(cur.lastrowid)
        conn.execute("UPDATE email_logs SET linked_bill_id = ? WHERE id = ?", (bill_id, log_id))

        target_user = None
        if assigned_user_id:
            u = conn.execute("SELECT * FROM users WHERE id = ?", (assigned_user_id,)).fetchone()
            target_user = dict(u) if u else None

    # Check if an already-ingested autopay/debit transaction already paid this bill!
    pre_matched = match_all_pending_bills(db, settings)
    with db.read() as conn:
        bill_after = conn.execute("SELECT status, total_amount_due, paid_amount, currency, autopay_date FROM bills WHERE id = ?", (bill_id,)).fetchone()
    if bill_after and bill_after["status"] == "paid":
        return {
            "status": "parsed_bill",
            "bill_id": bill_id,
            "bill_status": "paid",
            "matched_existing": pre_matched,
            "account_id": account["id"],
            "is_shared": bool(is_shared),
            "assigned_to_user_id": assigned_user_id,
            "parse_method": result.parse_method,
            "matched_rule_id": matched_rule_id,
            "learned_rule": learned_rule_info,
            "email_log_id": log_id,
        }

    ap_eval = evaluate_autopay_bill(
        dict(bill_after) if bill_after else {
            "autopay_date": b.autopay_date,
            "total_amount_due": b.total_amount_due,
            "paid_amount": 0.0,
            "currency": b.currency,
            "status": "pending",
        },
        account.get("current_balance"),
    )
    if target_user and ap_eval["actionable"]:
        if ap_eval["state"] == "low_balance":
            title = f"Low Balance for Autopay: {b.biller_name} ({format_money(b.total_amount_due, b.currency)})"
            msg = f"{ap_eval['reason']}."
            prio = "high"
        else:
            title = f"New Bill: {b.biller_name} ({format_money(b.total_amount_due, b.currency)})"
            msg = (
                f"Total amount due: {format_money(b.total_amount_due, b.currency)}, due on {b.due_date}."
                + (
                    f" (Minimum due {format_money(b.minimum_amount_due, b.currency)} noted, daily alerts track total due.)"
                    if b.minimum_amount_due is not None
                    else ""
                )
            )
            prio = "default"
        delivery = deliver_user_alert(target_user, title, msg, settings, priority=prio)
        with db.write() as conn:
            conn.execute(
                "INSERT INTO alerts(user_id, bill_id, alert_date, alert_type, title, message, delivery_status, created_at) "
                "VALUES (?, ?, ?, 'bill_new', ?, ?, ?, ?)",
                (target_user["id"], bill_id, local_today(), title, msg, delivery, utc_now()),
            )

    return {
        "status": "parsed_bill",
        "bill_id": bill_id,
        "account_id": account["id"],
        "is_shared": bool(is_shared),
        "assigned_to_user_id": assigned_user_id,
        "parse_method": result.parse_method,
        "matched_rule_id": matched_rule_id,
        "learned_rule": learned_rule_info,
        "email_log_id": log_id,
    }


def sync_mailbox(db: Database, settings: Settings, mailbox_id: int) -> dict[str, Any]:
    lock = _get_mailbox_lock(mailbox_id)
    if not lock.acquire(blocking=False):
        logger.info("imap_sync_skipped mailbox_id=%d reason=busy", mailbox_id)
        return {"ok": True, "mailbox_id": mailbox_id, "skipped_busy": True}
    try:
        return _sync_mailbox_locked(db, settings, mailbox_id)
    finally:
        lock.release()


def _sync_mailbox_locked(db: Database, settings: Settings, mailbox_id: int) -> dict[str, Any]:
    with db.read() as conn:
        row = conn.execute("SELECT * FROM mailboxes WHERE id = ?", (mailbox_id,)).fetchone()
    if not row:
        logger.warning("imap_sync_failed mailbox_id=%d error=mailbox_not_found", mailbox_id)
        return {"ok": False, "error": "mailbox_not_found"}
    mailbox = dict(row)

    password = ""
    if mailbox.get("password_env"):
        password = os.environ.get(mailbox["password_env"], "")
    if not password:
        password = mailbox.get("password_value") or ""
    if not password:
        err = f"Missing IMAP password (set env var {mailbox.get('password_env') or 'or mailbox password'})"
        logger.warning("imap_sync_failed mailbox=%s(id=%d) error=%s", mailbox["label"], mailbox_id, err)
        with db.write() as conn:
            conn.execute("UPDATE mailboxes SET last_error = ? WHERE id = ?", (err, mailbox_id))
        return {"ok": False, "mailbox_id": mailbox_id, "label": mailbox["label"], "error": err}

    summary: dict[str, Any] = {
        "ok": True,
        "mailbox_id": mailbox_id,
        "label": mailbox["label"],
        "fetched": 0,
        "parsed_txn": 0,
        "parsed_bill": 0,
        "skipped": 0,
        "duplicate": 0,
        "failed": 0,
    }
    client = None
    try:
        if mailbox.get("use_ssl", 1):
            client = imaplib.IMAP4_SSL(mailbox["imap_host"], int(mailbox["imap_port"]), timeout=25)
        else:
            client = imaplib.IMAP4(mailbox["imap_host"], int(mailbox["imap_port"]), timeout=25)
        client.login(mailbox["imap_user"], password)
        status, _ = client.select(mailbox["folder"] or "INBOX", readonly=True)
        if status != "OK":
            raise RuntimeError(f"Could not select folder {mailbox['folder']}")

        last_uid = int(mailbox.get("last_uid") or 0)
        since_tok = _imap_since_date(settings.email_start_date)
        search_parts: list[str] = []
        if last_uid > 0:
            search_parts.append(f"UID {last_uid + 1}:*")
        if since_tok:
            search_parts.append(f"SINCE {since_tok}")
        criteria = " ".join(search_parts) if search_parts else "ALL"
        logger.info(
            "imap_sync_start mailbox=%s(id=%d) host=%s folder=%s last_uid=%d criteria=%r",
            mailbox["label"],
            mailbox_id,
            mailbox["imap_host"],
            mailbox["folder"] or "INBOX",
            last_uid,
            criteria,
        )
        status, data = client.uid("search", None, criteria)
        if status != "OK" or not data or not data[0]:
            with db.write() as conn:
                conn.execute(
                    "UPDATE mailboxes SET last_synced_at = ?, last_error = '' WHERE id = ?",
                    (utc_now(), mailbox_id),
                )
            logger.info(
                "imap_sync_done mailbox=%s(id=%d) search_status=%s new_uids=0 last_uid=%d",
                mailbox["label"],
                mailbox_id,
                status,
                last_uid,
            )
            return summary

        raw_uids = [int(u) for u in data[0].split() if u.isdigit()]
        uids = [u for u in raw_uids if u > last_uid]
        if not uids:
            with db.write() as conn:
                conn.execute(
                    "UPDATE mailboxes SET last_synced_at = ?, last_error = '' WHERE id = ?",
                    (utc_now(), mailbox_id),
                )
            logger.info(
                "imap_sync_done mailbox=%s(id=%d) raw_uids=%d new_uids=0 last_uid=%d",
                mailbox["label"],
                mailbox_id,
                len(raw_uids),
                last_uid,
            )
            return summary
        # Cap per-sync batch so very large historic inboxes process smoothly
        uids = sorted(uids)[:100]
        logger.info(
            "imap_sync_uids mailbox=%s(id=%d) raw_uids=%d processing=%d",
            mailbox["label"],
            mailbox_id,
            len(raw_uids),
            len(uids),
        )
        max_uid = last_uid

        for uid in uids:
            max_uid = max(max_uid, uid)
            st, msg_data = client.uid("fetch", str(uid), "(RFC822)")
            if st != "OK" or not msg_data:
                continue
            raw_bytes = None
            for part in msg_data:
                if isinstance(part, tuple) and len(part) >= 2:
                    raw_bytes = part[1]
                    break
            if not raw_bytes:
                continue
            summary["fetched"] += 1
            try:
                msg = email.message_from_bytes(raw_bytes)
                sender = _decode_mime(msg.get("From"))
                subject = _decode_mime(msg.get("Subject"))
                msg_id = str(msg.get("Message-ID") or "").strip()
                received_at = ""
                if msg.get("Date"):
                    try:
                        received_at = parsedate_to_datetime(msg["Date"]).isoformat(timespec="seconds")
                    except Exception:
                        received_at = ""
                body = extract_email_text(msg)
                if not email_matches_filters(
                    subject,
                    body,
                    mailbox.get("subject_filter") or "",
                    mailbox.get("body_filter") or "",
                    mailbox.get("filter_match") or "any",
                ):
                    logger.info(
                        "email_parse mailbox=%s email_ts=%s subject=%r status=skipped reason=filter_mismatch",
                        mailbox["label"],
                        received_at or "-",
                        subject[:160],
                    )
                    summary["skipped"] += 1
                    continue
                res = process_email_message(
                    db,
                    settings,
                    sender=sender,
                    subject=subject,
                    body=body,
                    received_at=received_at,
                    message_id=msg_id,
                    mailbox=mailbox,
                    imap_uid=uid,
                )
                st_key = res.get("status", "failed")
                if st_key in summary:
                    summary[st_key] += 1
            except Exception as email_exc:
                logger.warning("Failed processing email UID %s in %s: %s", uid, mailbox["label"], email_exc)
                summary["failed"] += 1
            with db.write() as conn:
                conn.execute(
                    "UPDATE mailboxes SET last_uid = ?, last_error = '' WHERE id = ?",
                    (max_uid, mailbox_id),
                )

        with db.write() as conn:
            conn.execute(
                "UPDATE mailboxes SET last_uid = ?, last_synced_at = ?, last_error = '' WHERE id = ?",
                (max_uid, utc_now(), mailbox_id),
            )
        logger.info(
            "imap_sync_done mailbox=%s(id=%d) fetched=%d parsed_txn=%d parsed_bill=%d "
            "skipped=%d duplicate=%d failed=%d last_uid=%d",
            mailbox["label"],
            mailbox_id,
            summary["fetched"],
            summary["parsed_txn"],
            summary["parsed_bill"],
            summary["skipped"],
            summary["duplicate"],
            summary["failed"],
            max_uid,
        )
        return summary
    except Exception as exc:
        err = str(exc)[:300]
        logger.warning("IMAP sync failed for %s: %s", mailbox["label"], err)
        with db.write() as conn:
            conn.execute(
                "UPDATE mailboxes SET last_error = ? WHERE id = ?",
                (err, mailbox_id),
            )
        return {"ok": False, "mailbox_id": mailbox_id, "label": mailbox["label"], "error": err}
    finally:
        if client is not None:
            try:
                client.logout()
            except Exception:
                pass


def sync_all_mailboxes(db: Database, settings: Settings) -> list[dict[str, Any]]:
    with db.read() as conn:
        rows = conn.execute("SELECT id FROM mailboxes WHERE enabled = 1 ORDER BY id ASC").fetchall()
    if not rows:
        logger.info("imap_sync_all count=0 reason=no_enabled_mailboxes")
        return []
    logger.info("imap_sync_all count=%d", len(rows))
    return [sync_mailbox(db, settings, int(r["id"])) for r in rows]


def _get_mailbox_password(mailbox: dict[str, Any]) -> str:
    password = ""
    if mailbox.get("password_env"):
        password = os.environ.get(mailbox["password_env"], "")
    if not password:
        password = mailbox.get("password_value") or ""
    return password


def preview_mailbox_emails(
    db: Database,
    settings: Settings,
    mailbox_id: int,
    subject_filter: str = "",
    body_filter: str = "",
    filter_match: str = "any",
    limit: int = 5,
    use_llm_fallback: bool = False,
    max_scan: int = 150,
) -> dict[str, Any]:
    """Fetch up to `limit` (default 5) recent emails matching subject and/or body filters and preview parsing."""
    with db.read() as conn:
        row = conn.execute("SELECT * FROM mailboxes WHERE id = ?", (mailbox_id,)).fetchone()
    if not row:
        return {"ok": False, "error": "mailbox_not_found"}
    mailbox = dict(row)

    eff_subj = subject_filter if subject_filter != "" else (mailbox.get("subject_filter") or "")
    eff_body = body_filter if body_filter != "" else (mailbox.get("body_filter") or "")
    eff_match = filter_match if filter_match in ("any", "all") else (mailbox.get("filter_match") or "any")

    password = _get_mailbox_password(mailbox)
    if not password:
        return {
            "ok": False,
            "error": f"Missing IMAP password (set env var {mailbox.get('password_env') or 'or mailbox password'})",
        }

    limit = max(1, min(20, int(limit or 5)))
    items: list[dict[str, Any]] = []
    scanned = 0
    client = None
    try:
        if mailbox.get("use_ssl", 1):
            client = imaplib.IMAP4_SSL(mailbox["imap_host"], int(mailbox["imap_port"]), timeout=25)
        else:
            client = imaplib.IMAP4(mailbox["imap_host"], int(mailbox["imap_port"]), timeout=25)
        client.login(mailbox["imap_user"], password)
        status, _ = client.select(mailbox["folder"] or "INBOX", readonly=True)
        if status != "OK":
            raise RuntimeError(f"Could not select folder {mailbox['folder']}")

        status, data = client.uid("search", None, "ALL")
        if status != "OK" or not data or not data[0]:
            return {"ok": True, "scanned": 0, "matched": 0, "items": []}

        # Scan newest-first so we quickly find at least 5 recent matching emails
        all_uids = sorted([int(u) for u in data[0].split() if u.isdigit()], reverse=True)[:max_scan]
        for uid in all_uids:
            if len(items) >= limit:
                break
            st, msg_data = client.uid("fetch", str(uid), "(RFC822)")
            if st != "OK" or not msg_data:
                continue
            raw_bytes = None
            for part in msg_data:
                if isinstance(part, tuple) and len(part) >= 2:
                    raw_bytes = part[1]
                    break
            if not raw_bytes:
                continue
            scanned += 1
            msg = email.message_from_bytes(raw_bytes)
            sender = _decode_mime(msg.get("From"))
            subject = _decode_mime(msg.get("Subject"))
            msg_id = str(msg.get("Message-ID") or "").strip()
            received_at = ""
            if msg.get("Date"):
                try:
                    received_at = parsedate_to_datetime(msg["Date"]).isoformat(timespec="seconds")
                except Exception:
                    received_at = ""
            body = extract_email_text(msg)
            if not email_matches_filters(subject, body, eff_subj, eff_body, eff_match):
                continue

            parsed = process_email_message(
                db,
                settings,
                sender=sender,
                subject=subject,
                body=body,
                received_at=received_at,
                message_id=msg_id,
                mailbox=mailbox,
                imap_uid=uid,
                dry_run=True,
                use_llm_fallback=use_llm_fallback,
                learn_regex=False,
            )
            items.append(
                {
                    "imap_uid": uid,
                    "message_id": msg_id,
                    "sender": sender,
                    "subject": subject,
                    "received_at": received_at,
                    "body_preview": strip_html(body)[:2500],
                    "parse": parsed,
                }
            )
        return {
            "ok": True,
            "mailbox_id": mailbox_id,
            "folder": mailbox["folder"],
            "subject_filter": eff_subj,
            "body_filter": eff_body,
            "filter_match": eff_match,
            "scanned": scanned,
            "matched": len(items),
            "items": items,
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:300]}
    finally:
        if client is not None:
            try:
                client.logout()
            except Exception:
                pass


def reprocess_email_log(
    db: Database,
    settings: Settings,
    log_id: int,
    fallback_owner_user_id: int | None = None,
) -> dict[str, Any]:
    """Re-run a logged email directly through the LLM using sender few-shot examples & balance context.

    Updates the linked transaction in-place (preserving user notes/shares/splits) or inserts a new one.
    """
    with db.read() as conn:
        log = conn.execute("SELECT * FROM email_logs WHERE id = ?", (int(log_id),)).fetchone()
    if not log:
        return {"ok": False, "error": "email_log_not_found"}
    log_d = dict(log)
    sender = log_d.get("sender") or ""
    subject = log_d.get("subject") or ""
    body_text = (log_d.get("raw_body") or log_d.get("body_preview") or "").strip()
    if not body_text and not subject:
        return {"ok": False, "error": "no_stored_email_body"}

    received_at = log_d.get("received_at") or ""
    fallback_date = received_at[:10] if received_at else None

    mailbox = None
    if log_d.get("mailbox_id"):
        with db.read() as conn:
            mb_row = conn.execute("SELECT * FROM mailboxes WHERE id = ?", (int(log_d["mailbox_id"]),)).fetchone()
            mailbox = dict(mb_row) if mb_row else None

    eff_owner_type = mailbox["owner_type"] if mailbox else "personal"
    eff_owner_user_id = (
        None
        if eff_owner_type == "joint"
        else (mailbox.get("owner_user_id") if mailbox else fallback_owner_user_id)
    )

    # Check if a transaction is already linked to this email log (either via linked_txn_id or raw_email_id)
    existing_txn = None
    with db.read() as conn:
        if log_d.get("linked_txn_id"):
            r = conn.execute("SELECT * FROM transactions WHERE id = ?", (int(log_d["linked_txn_id"]),)).fetchone()
            existing_txn = dict(r) if r else None
        if not existing_txn:
            r = conn.execute("SELECT * FROM transactions WHERE raw_email_id = ? ORDER BY id DESC LIMIT 1", (int(log_id),)).fetchone()
            existing_txn = dict(r) if r else None

    few_shot_examples = find_matching_examples(db, sender, subject)
    example_matched_id: int | None = int(few_shot_examples[0]["id"]) if few_shot_examples else None
    hint_acct_id = _extract_account_id(f"{subject}\n{body_text}")
    hint_avail_bal = extract_available_balance(f"{subject}\n{body_text}")
    hint_amt_m = AMT_RE.search(f"{subject}\n{body_text}")
    hint_amt = parse_amount(hint_amt_m.group(1)) if hint_amt_m else (float(existing_txn["amount"]) if existing_txn else None)
    candidate_acct = None
    if existing_txn:
        with db.read() as conn:
            ar = conn.execute("SELECT * FROM accounts WHERE id = ?", (int(existing_txn["account_id"]),)).fetchone()
            candidate_acct = dict(ar) if ar else None
    if not candidate_acct:
        candidate_acct = _find_candidate_account(db, mailbox, hint_acct_id, eff_owner_type, eff_owner_user_id)
    hint_ts_iso, hint_ep, _, hint_ts_src = _resolve_txn_timestamp(
        (existing_txn["txn_date"] if existing_txn else (fallback_date or "")),
        body_text,
        received_at,
    )
    prev_bal_ctx, prev_iso_ctx, _ = _find_previous_balance_for_txn(
        db,
        candidate_acct,
        hint_ep,
        exclude_txn_id=int(existing_txn["id"]) if existing_txn else None,
    )
    account_context = format_account_context(
        candidate_acct,
        email_amount=hint_amt,
        email_available_balance=hint_avail_bal,
        prev_balance_override=prev_bal_ctx,
        prev_balance_label=prev_iso_ctx,
        use_account_balance=False,
    )
    if hint_ts_iso:
        account_context = (f"{account_context}\n" if account_context else "") + f"Email/transaction timestamp (UTC): {hint_ts_iso} ({hint_ts_src})"

    if not settings.openrouter_api_key:
        return {"ok": False, "error": "llm_not_configured"}

    active_model = db.get_setting("openrouter_model", "").strip() or settings.openrouter_model
    result = parse_email_with_openrouter(
        sender,
        subject,
        body_text,
        settings,
        fallback_date=fallback_date,
        model_override=active_model,
        few_shot_examples=few_shot_examples,
        account_context=account_context,
    )

    now = utc_now()
    needs_review = 0 if few_shot_examples else (1 if result.kind in ("transaction", "bill", "unknown") else 0)
    review_reason = "" if needs_review == 0 else "no_few_shot_example"

    parsed_payload: dict[str, Any] = {"kind": result.kind}
    if result.transaction:
        parsed_payload["transaction"] = result.transaction.__dict__
    if result.bill:
        parsed_payload["bill"] = result.bill.__dict__

    if result.kind == "skip":
        with db.write() as conn:
            conn.execute(
                "UPDATE email_logs SET status = 'skipped', parse_method = 'llm', parsed_json = ?, "
                "llm_model = ?, llm_tokens = llm_tokens + ?, example_matched_id = ?, needs_review = 0, "
                "review_reason = '', detail = ? WHERE id = ?",
                (
                    json.dumps(parsed_payload, ensure_ascii=False)[:4000],
                    result.llm_model,
                    result.llm_tokens,
                    example_matched_id,
                    f"Reprocessed (LLM skip): {result.reason}"[:300],
                    int(log_id),
                ),
            )
        return {"ok": True, "status": "skipped", "reason": result.reason, "example_matched_id": example_matched_id}

    if result.kind == "unknown" or (not result.transaction and not result.bill):
        with db.write() as conn:
            conn.execute(
                "UPDATE email_logs SET status = 'failed', parse_method = 'llm', parsed_json = ?, "
                "llm_model = ?, llm_tokens = llm_tokens + ?, example_matched_id = ?, needs_review = 1, "
                "review_reason = ?, detail = ? WHERE id = ?",
                (
                    json.dumps(parsed_payload, ensure_ascii=False)[:4000],
                    result.llm_model,
                    result.llm_tokens,
                    example_matched_id,
                    review_reason or "llm_failed",
                    f"Reprocess failed: {result.reason}"[:300],
                    int(log_id),
                ),
            )
        return {"ok": False, "error": result.reason or "llm_reprocess_failed", "needs_review": True}

    if result.kind == "transaction" and result.transaction:
        t = result.transaction
        if t.available_balance is None:
            t.available_balance = extract_available_balance(body_text)
        low_txt = f"{subject} {body_text}".lower()
        hint_type = (
            "credit_card"
            if "credit card" in low_txt or "card ending" in low_txt
            else ("investment" if t.category_type == "investment" else "bank")
        )
        account = _resolve_account_for_email(
            db, mailbox, t.account_identifier, t.institution, eff_owner_user_id, eff_owner_type, t.currency,
            hint_account_type=hint_type, sample_merchant=t.merchant, sample_subject=subject,
        )
        txn_ts_iso, txn_epoch, txn_time_val, _ts_src = _resolve_txn_timestamp(
            t.txn_date, body_text, received_at, llm_time=t.txn_time or ""
        )
        if _ts_src == "email_header" and txn_epoch is not None:
            from datetime import datetime as _dt

            t.txn_date = _dt.fromtimestamp(txn_epoch, tz=get_local_tz()).strftime("%Y-%m-%d")
        t.txn_time = txn_time_val

        old_delta_for_target = existing_txn.get("balance_delta") if existing_txn else None
        if existing_txn and int(existing_txn["account_id"]) != int(account["id"]):
            # Reverting the previous account before applying delta/snapshot to the new account
            with db.write() as conn:
                _revert_txn_balance_delta(
                    conn,
                    int(existing_txn["account_id"]),
                    existing_txn.get("balance_delta"),
                    existing_txn.get("available_balance"),
                )
            old_delta_for_target = None

        bal_info = _correlate_balance_and_update_account(
            db,
            account,
            t,
            txn_ts_iso,
            txn_epoch,
            exclude_txn_id=int(existing_txn["id"]) if existing_txn else None,
            old_balance_delta=old_delta_for_target,
        )
        parsed_payload["transaction"] = t.__dict__
        parsed_json_str = json.dumps(parsed_payload, ensure_ascii=False)

        action = "updated"
        if existing_txn:
            txn_id = int(existing_txn["id"])
            with db.write() as conn:
                conn.execute(
                    "UPDATE transactions SET account_id = ?, owner_user_id = ?, txn_date = ?, txn_time = ?, txn_ts = ?, "
                    "amount = ?, currency = ?, direction = ?, category_type = ?, category = ?, merchant = ?, "
                    "description = ?, reference_id = ?, available_balance = ?, balance_delta = ?, parse_method = 'llm', "
                    "transfer_pair_id = CASE WHEN ? = 'self_transfer' THEN transfer_pair_id ELSE NULL END, "
                    "transfer_kind = CASE WHEN ? = 'self_transfer' THEN transfer_kind ELSE '' END, "
                    "updated_at = ? WHERE id = ?",
                    (
                        account["id"],
                        account["owner_user_id"],
                        t.txn_date,
                        txn_time_val,
                        txn_ts_iso,
                        t.amount,
                        t.currency,
                        t.direction,
                        t.category_type,
                        t.category,
                        t.merchant,
                        t.description,
                        t.reference_id,
                        t.available_balance,
                        bal_info.get("applied_delta"),
                        t.category_type,
                        t.category_type,
                        now,
                        txn_id,
                    ),
                )
        else:
            action = "created"
            dedup_hash = compute_txn_dedup_hash(
                account["id"], t.txn_date, t.amount, t.direction, t.merchant, t.reference_id
            )
            is_shared = 1 if account["owner_type"] == "joint" else 0
            with db.write() as conn:
                dup = conn.execute("SELECT id FROM transactions WHERE dedup_hash = ?", (dedup_hash,)).fetchone()
                if dup:
                    txn_id = int(dup["id"])
                    action = "linked_existing"
                else:
                    txn_id = int(
                        conn.execute(
                            "INSERT INTO transactions(account_id, owner_user_id, txn_date, txn_time, txn_ts, amount, currency, "
                            "direction, category_type, category, merchant, description, reference_id, dedup_hash, "
                            "is_shared, split_mode, home_share_pct, source, parse_method, available_balance, balance_delta, raw_email_id, created_at, updated_at) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'joint_covered', 100.0, 'email', 'llm', ?, ?, ?, ?, ?)",
                            (
                                account["id"],
                                account["owner_user_id"],
                                t.txn_date,
                                txn_time_val,
                                txn_ts_iso,
                                t.amount,
                                t.currency,
                                t.direction,
                                t.category_type,
                                t.category,
                                t.merchant,
                                t.description,
                                t.reference_id,
                                dedup_hash,
                                is_shared,
                                t.available_balance,
                                bal_info.get("applied_delta"),
                                int(log_id),
                                now,
                                now,
                            ),
                        ).lastrowid
                    )

        detail = f"Reprocessed ({action}): {t.direction} {t.category_type} {t.currency} {t.amount} @ {t.merchant}"
        if bal_info.get("reason"):
            detail += f" [{bal_info.get('reason')}]"
        with db.write() as conn:
            conn.execute(
                "UPDATE email_logs SET status = 'parsed_txn', parse_method = 'llm', parsed_json = ?, "
                "llm_model = ?, llm_tokens = llm_tokens + ?, example_matched_id = ?, needs_review = ?, "
                "review_reason = ?, linked_txn_id = ?, detail = ? WHERE id = ?",
                (
                    parsed_json_str[:4000],
                    result.llm_model,
                    result.llm_tokens,
                    example_matched_id,
                    needs_review,
                    review_reason,
                    txn_id,
                    detail[:300],
                    int(log_id),
                ),
            )
        match_transaction_to_bills(db, txn_id, settings)
        apply_counterparty_transfer_check(db, txn_id)
        reconcile_internal_transfers(db)
        return {
            "ok": True,
            "status": "parsed_txn",
            "action": action,
            "transaction_id": txn_id,
            "example_matched_id": example_matched_id,
            "needs_review": bool(needs_review),
            "balance_info": bal_info,
            "parsed": parsed_payload,
        }

    # Bill path
    assert result.bill is not None
    b = result.bill
    account = _resolve_account_for_email(
        db,
        mailbox,
        b.account_identifier,
        b.biller_name,
        eff_owner_user_id,
        eff_owner_type,
        b.currency,
        hint_account_type="credit_card" if b.bill_type == "credit_card" else "bank",
    )
    with db.write() as conn:
        if log_d.get("linked_bill_id"):
            bill_id = int(log_d["linked_bill_id"])
            conn.execute(
                "UPDATE bills SET biller_name = ?, bill_type = ?, account_identifier = ?, total_amount_due = ?, "
                "minimum_amount_due = ?, due_date = ?, autopay_date = ?, currency = ?, parse_method = 'llm', updated_at = ? WHERE id = ?",
                (b.biller_name, b.bill_type, b.account_identifier, b.total_amount_due, b.minimum_amount_due, b.due_date, b.autopay_date or "", b.currency, now, bill_id),
            )
        else:
            dhash = compute_bill_dedup_hash(b.biller_name, b.account_identifier, b.due_date, b.total_amount_due)
            existing_b = conn.execute("SELECT id FROM bills WHERE dedup_hash = ?", (dhash,)).fetchone()
            if existing_b:
                bill_id = int(existing_b["id"])
            else:
                bill_id = int(
                    conn.execute(
                        "INSERT INTO bills(account_id, biller_name, bill_type, account_identifier, statement_key, "
                        "total_amount_due, minimum_amount_due, paid_amount, currency, due_date, autopay_date, assigned_to_user_id, "
                        "is_shared, status, source, parse_method, dedup_hash, raw_email_id, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, 0.0, ?, ?, ?, ?, ?, 'pending', 'email', 'llm', ?, ?, ?, ?)",
                        (
                            account["id"], b.biller_name, b.bill_type, b.account_identifier, b.statement_key,
                            b.total_amount_due, b.minimum_amount_due, b.currency, b.due_date, b.autopay_date or "",
                            account["owner_user_id"], 1 if account["owner_type"] == "joint" else 0,
                            dhash, int(log_id), now, now,
                        ),
                    ).lastrowid
                )
        conn.execute(
            "UPDATE email_logs SET status = 'parsed_bill', parse_method = 'llm', parsed_json = ?, "
            "llm_model = ?, llm_tokens = llm_tokens + ?, example_matched_id = ?, needs_review = ?, "
            "review_reason = ?, linked_bill_id = ?, detail = ? WHERE id = ?",
            (
                json.dumps(parsed_payload, ensure_ascii=False)[:4000],
                result.llm_model,
                result.llm_tokens,
                example_matched_id,
                needs_review,
                review_reason,
                bill_id,
                f"Reprocessed bill: {b.biller_name} {b.currency} {b.total_amount_due}"[:300],
                int(log_id),
            ),
        )
    return {"ok": True, "status": "parsed_bill", "bill_id": bill_id, "parsed": parsed_payload, "needs_review": bool(needs_review)}


def apply_admin_review_to_email_log(
    db: Database,
    settings: Settings,
    log_id: int,
    expected_json: Any,
    apply_to_ledger: bool = True,
    save_as_example: bool = False,
    example_name: str = "",
    subject_pattern: str = "",
    processing_context: str = "",
) -> dict[str, Any]:
    """Save admin-corrected JSON for an email log, optionally update transaction & create a few-shot example."""
    with db.read() as conn:
        log = conn.execute("SELECT * FROM email_logs WHERE id = ?", (int(log_id),)).fetchone()
    if not log:
        raise LookupError("email_log_not_found")
    log_d = dict(log)
    normalized = validate_and_normalize_example_json(expected_json)
    now = utc_now()
    saved_example = None
    updated_txn_id: int | None = None

    if save_as_example:
        sample_email = f"Subject: {log_d.get('subject') or ''}\nFrom: {log_d.get('sender') or ''}\n\n{(log_d.get('raw_body') or log_d.get('body_preview') or '').strip()}"
        saved_example = upsert_example(
            db,
            sender_email=log_d.get("sender") or "",
            sample_email=sample_email,
            expected_json=normalized,
            name=example_name or f"Admin: {(log_d.get('subject') or '')[:48]}",
            subject_pattern=subject_pattern,
            processing_context=processing_context,
            source="admin_review",
        )

    if apply_to_ledger and normalized["kind"] == "transaction":
        t = normalized["transaction"]
        with db.read() as conn:
            existing_txn = None
            if log_d.get("linked_txn_id"):
                r = conn.execute("SELECT * FROM transactions WHERE id = ?", (int(log_d["linked_txn_id"]),)).fetchone()
                existing_txn = dict(r) if r else None
            if not existing_txn:
                r = conn.execute("SELECT * FROM transactions WHERE raw_email_id = ? ORDER BY id DESC LIMIT 1", (int(log_id),)).fetchone()
                existing_txn = dict(r) if r else None
        if existing_txn:
            updated_txn_id = int(existing_txn["id"])
            old_amt = float(existing_txn.get("amount") or 0.0)
            old_dir = str(existing_txn.get("direction") or "")
            old_type = str(existing_txn.get("category_type") or "")
            financial_changed = (
                abs(float(t["amount"]) - old_amt) > 0.001
                or t["direction"] != old_dir
                or t["category_type"] != old_type
            )
            with db.write() as conn:
                new_avail = t.get("available_balance")
                if new_avail is not None:
                    new_delta = existing_txn.get("balance_delta")
                    cand_iso = _date_or_ts_to_utc_iso(t["txn_date"], t.get("txn_time") or "")
                    conn.execute(
                        "UPDATE accounts SET current_balance = ?, balance_updated_at = ? WHERE id = ?",
                        (round(float(new_avail), 2), cand_iso or utc_now(), int(existing_txn["account_id"])),
                    )
                else:
                    new_avail = existing_txn.get("available_balance")
                    new_delta = _reconcile_txn_balance_change(
                        conn,
                        int(existing_txn["account_id"]),
                        old_balance_delta=existing_txn.get("balance_delta"),
                        available_balance=new_avail,
                        new_direction=t["direction"],
                        new_category_type=t["category_type"],
                        new_amount=float(t["amount"]),
                        new_transfer_kind=str(existing_txn.get("transfer_kind") or ""),
                        txn_date=t["txn_date"],
                        txn_time=t.get("txn_time") or "",
                        allow_initial_apply=financial_changed,
                    )
                conn.execute(
                    "UPDATE transactions SET txn_date = ?, txn_time = ?, amount = ?, currency = ?, "
                    "direction = ?, category_type = ?, category = ?, merchant = ?, description = ?, "
                    "reference_id = ?, available_balance = ?, balance_delta = ?, "
                    "transfer_pair_id = CASE WHEN ? = 'self_transfer' THEN transfer_pair_id ELSE NULL END, "
                    "transfer_kind = CASE WHEN ? = 'self_transfer' THEN transfer_kind ELSE '' END, "
                    "updated_at = ? WHERE id = ?",
                    (
                        t["txn_date"], t["txn_time"], t["amount"], t["currency"],
                        t["direction"], t["category_type"], t["category"], t["merchant"],
                        t["description"], t["reference_id"], new_avail, new_delta,
                        t["category_type"], t["category_type"],
                        now, updated_txn_id,
                    ),
                )

    with db.write() as conn:
        conn.execute(
            "UPDATE email_logs SET parsed_json = ?, needs_review = 0, review_reason = '', "
            "example_matched_id = COALESCE(?, example_matched_id), linked_txn_id = COALESCE(?, linked_txn_id), "
            "detail = ? WHERE id = ?",
            (
                json.dumps(normalized, ensure_ascii=False)[:4000],
                int(saved_example["id"]) if saved_example else None,
                updated_txn_id,
                f"Admin reviewed{' + saved example' if saved_example else ''}"[:300],
                int(log_id),
            ),
        )
    return {
        "ok": True,
        "email_log_id": int(log_id),
        "updated_transaction_id": updated_txn_id,
        "saved_example": saved_example,
        "normalized": normalized,
    }
