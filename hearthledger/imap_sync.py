from __future__ import annotations

import email
import hashlib
import imaplib
import logging
import os
from email.header import decode_header
from email.message import Message
from email.utils import parsedate_to_datetime
from typing import Any

from .billing import format_money, match_transaction_to_bills
from .config import Settings
from .db import Database, local_today, utc_now
from .llm import parse_email_with_openrouter
from .notifier import deliver_user_alert
from .parser import (
    ParseResult,
    compute_bill_dedup_hash,
    compute_txn_dedup_hash,
    parse_email_regex,
    strip_html,
)

logger = logging.getLogger(__name__)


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


def _resolve_account_for_email(
    db: Database,
    mailbox: dict[str, Any] | None,
    account_identifier: str,
    institution: str,
    default_owner_user_id: int | None,
    default_owner_type: str,
    currency: str,
    hint_account_type: str = "bank",
) -> dict[str, Any]:
    """Match an incoming parsed email to an existing account, or auto-create a fallback.

    When a mailbox is marked 'joint' (e.g. one shared inbox receiving cards for USER1, USER2,
    and JOINT), exact last-4 identifier matching checks ALL active accounts so `1234` routes
    to Card A (USER1), `2345` to Card B (USER2), and `9012` to Joint automatically.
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
) -> dict[str, Any]:
    """Run full ingestion pipeline: dedup -> regex -> OpenRouter fallback -> persist -> match bills."""
    fallback_date = None
    if received_at:
        fallback_date = received_at[:10]
    msg_id = message_id.strip() or hashlib.sha256(
        f"{sender}|{subject}|{received_at}|{body[:200]}".encode("utf-8")
    ).hexdigest()

    if not dry_run:
        with db.read() as conn:
            dup = conn.execute(
                "SELECT id, status FROM email_logs WHERE message_id = ?", (msg_id,)
            ).fetchone()
            if dup:
                return {"status": "duplicate", "email_log_id": dup["id"], "previous_status": dup["status"]}

    result: ParseResult = parse_email_regex(
        sender, subject, body, fallback_date=fallback_date, default_currency=settings.default_currency
    )

    if result.kind == "unknown" and use_llm_fallback and settings.openrouter_api_key:
        active_model = db.get_setting("openrouter_model", "").strip() or settings.openrouter_model
        llm_res = parse_email_with_openrouter(
            sender, subject, body, settings, fallback_date=fallback_date, model_override=active_model
        )
        result = llm_res

    if dry_run:
        out: dict[str, Any] = {
            "status": f"preview_{result.kind}",
            "kind": result.kind,
            "parse_method": result.parse_method,
            "llm_model": result.llm_model,
            "llm_tokens": result.llm_tokens,
            "reason": result.reason,
        }
        if result.transaction:
            out["transaction"] = result.transaction.__dict__
        if result.bill:
            out["bill"] = result.bill.__dict__
        return out

    now = utc_now()
    mailbox_id = mailbox["id"] if mailbox else None
    eff_owner_type = owner_type or (mailbox["owner_type"] if mailbox else "personal")
    eff_owner_user_id = (
        None
        if eff_owner_type == "joint"
        else (owner_user_id if owner_user_id is not None else (mailbox.get("owner_user_id") if mailbox else None))
    )

    def _log_email(status: str, detail: str = "") -> int:
        with db.write() as conn:
            cur = conn.execute(
                "INSERT INTO email_logs(mailbox_id, message_id, imap_uid, sender, subject, received_at, "
                "status, parse_method, llm_model, llm_tokens, detail, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    mailbox_id,
                    msg_id,
                    imap_uid,
                    sender[:160],
                    subject[:200],
                    received_at,
                    status,
                    result.parse_method,
                    result.llm_model,
                    result.llm_tokens,
                    detail[:300],
                    now,
                ),
            )
            return int(cur.lastrowid)

    if result.kind == "skip":
        log_id = _log_email("skipped", result.reason)
        return {"status": "skipped", "reason": result.reason, "email_log_id": log_id}

    if result.kind == "unknown" or (not result.transaction and not result.bill):
        log_id = _log_email("failed", result.reason or "unparsed")
        return {"status": "failed", "reason": result.reason, "email_log_id": log_id}

    if result.kind == "transaction" and result.transaction:
        t = result.transaction
        low_txt = f"{subject} {body}".lower()
        hint_type = (
            "credit_card"
            if "credit card" in low_txt or "card ending" in low_txt
            else ("investment" if t.category_type == "investment" else "bank")
        )
        account = _resolve_account_for_email(
            db, mailbox, t.account_identifier, t.institution, eff_owner_user_id, eff_owner_type, t.currency, hint_account_type=hint_type
        )
        dedup_hash = compute_txn_dedup_hash(
            account["id"], t.txn_date, t.amount, t.direction, t.merchant, t.reference_id
        )
        with db.read() as conn:
            exists = conn.execute("SELECT id FROM transactions WHERE dedup_hash = ?", (dedup_hash,)).fetchone()
        if exists:
            log_id = _log_email("duplicate", f"Matches transaction #{exists['id']}")
            return {"status": "duplicate", "transaction_id": exists["id"], "email_log_id": log_id}

        log_id = _log_email("parsed_txn", f"{t.merchant} {t.currency} {t.amount}")
        is_shared = 1 if account["owner_type"] == "joint" else 0
        split_mode = "joint_covered"
        with db.write() as conn:
            cur = conn.execute(
                "INSERT INTO transactions(account_id, owner_user_id, txn_date, txn_time, amount, currency, "
                "direction, category_type, category, merchant, description, reference_id, dedup_hash, "
                "is_shared, split_mode, home_share_pct, source, parse_method, raw_email_id, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 100.0, 'email', ?, ?, ?, ?)",
                (
                    account["id"],
                    account["owner_user_id"],
                    t.txn_date,
                    t.txn_time,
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
                    log_id,
                    now,
                    now,
                ),
            )
            txn_id = int(cur.lastrowid)

        matched_bills = match_transaction_to_bills(db, txn_id, settings)
        return {
            "status": "parsed_txn",
            "transaction_id": txn_id,
            "account_id": account["id"],
            "is_shared": bool(is_shared),
            "parse_method": result.parse_method,
            "matched_bills": matched_bills,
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
    log_id = _log_email("parsed_bill", f"{b.biller_name} total={b.total_amount_due} due={b.due_date}")
    with db.write() as conn:
        cur = conn.execute(
            "INSERT INTO bills(account_id, biller_name, bill_type, account_identifier, statement_key, "
            "total_amount_due, minimum_amount_due, paid_amount, currency, due_date, assigned_to_user_id, "
            "is_shared, status, source, parse_method, dedup_hash, raw_email_id, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 0.0, ?, ?, ?, ?, 'pending', 'email', ?, ?, ?, ?, ?)",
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

        target_user = None
        if assigned_user_id:
            u = conn.execute("SELECT * FROM users WHERE id = ?", (assigned_user_id,)).fetchone()
            target_user = dict(u) if u else None

    if target_user:
        title = f"New Bill: {b.biller_name} ({format_money(b.total_amount_due, b.currency)})"
        msg = (
            f"Total amount due: {format_money(b.total_amount_due, b.currency)}, due on {b.due_date}."
            + (
                f" (Minimum due {format_money(b.minimum_amount_due, b.currency)} noted, daily alerts track total due.)"
                if b.minimum_amount_due is not None
                else ""
            )
        )
        delivery = deliver_user_alert(target_user, title, msg, settings, priority="default")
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
        "email_log_id": log_id,
    }


def sync_mailbox(db: Database, settings: Settings, mailbox_id: int) -> dict[str, Any]:
    with db.read() as conn:
        row = conn.execute("SELECT * FROM mailboxes WHERE id = ?", (mailbox_id,)).fetchone()
    if not row:
        return {"ok": False, "error": "mailbox_not_found"}
    mailbox = dict(row)

    password = ""
    if mailbox.get("password_env"):
        password = os.environ.get(mailbox["password_env"], "")
    if not password:
        password = mailbox.get("password_value") or ""
    if not password:
        err = f"Missing IMAP password (set env var {mailbox.get('password_env') or 'or mailbox password'})"
        with db.write() as conn:
            conn.execute("UPDATE mailboxes SET last_error = ? WHERE id = ?", (err, mailbox_id))
        return {"ok": False, "error": err}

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
        criteria = f"UID {last_uid + 1}:*" if last_uid > 0 else "ALL"
        status, data = client.uid("search", None, criteria)
        if status != "OK" or not data or not data[0]:
            with db.write() as conn:
                conn.execute(
                    "UPDATE mailboxes SET last_synced_at = ?, last_error = '' WHERE id = ?",
                    (utc_now(), mailbox_id),
                )
            return summary

        uids = [int(u) for u in data[0].split() if u.isdigit() and int(u) > last_uid]
        # Cap per-sync batch so very large historic inboxes process smoothly
        uids = sorted(uids)[:100]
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
            msg = email.message_from_bytes(raw_bytes)
            sender = _decode_mime(msg.get("From"))
            subject = _decode_mime(msg.get("Subject"))
            msg_id = (msg.get("Message-ID") or "").strip()
            received_at = ""
            if msg.get("Date"):
                try:
                    received_at = parsedate_to_datetime(msg["Date"]).isoformat(timespec="seconds")
                except Exception:
                    received_at = ""
            body = extract_email_text(msg)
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

        with db.write() as conn:
            conn.execute(
                "UPDATE mailboxes SET last_uid = ?, last_synced_at = ?, last_error = '' WHERE id = ?",
                (max_uid, utc_now(), mailbox_id),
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
    return [sync_mailbox(db, settings, int(r["id"])) for r in rows]
