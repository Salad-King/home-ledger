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

from .billing import format_money, match_all_pending_bills, match_transaction_to_bills
from .config import Settings
from .db import Database, local_today, utc_now
from .judge import (
    load_enabled_rules,
    record_rule_outcome,
    should_run_judge,
    verify_and_save_learned_rule,
)
from .llm import (
    judge_parse_with_openrouter,
    parse_email_with_openrouter,
    synthesize_regex_rule_with_openrouter,
)
from .notifier import deliver_user_alert
from .timeline import correlate_single_transaction, get_local_tz, parse_iso_timestamp
from .transfers import apply_counterparty_transfer_check, reconcile_internal_transfers
from .parser import (
    ParseResult,
    compute_bill_dedup_hash,
    compute_txn_dedup_hash,
    email_matches_filters,
    parse_email_regex,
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
    run_judge: bool | None = None,
    learn_regex: bool = True,
) -> dict[str, Any]:
    """Run full ingestion pipeline:

    1. Deduplicate by Message-ID.
    2. Try learned regex rules (from `regex_rules`) then built-in regex templates.
    3. If regex misses and OpenRouter is configured, fall back to LLM AND ask LLM to
       synthesize a reusable verified Python regex rule for future emails.
    4. If regex matched, run LLM-as-a-Judge according to the Week 1 (100%) -> Day 7+
       (seeded random 10/day) schedule; on judge FAIL, apply corrected parse and
       synthesize a corrected regex rule.
    """
    fallback_date = received_at[:10] if received_at else None
    clean_body = strip_html(body)
    body_preview = clean_body[:2500]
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

    learned_rules = load_enabled_rules(db)
    result: ParseResult = parse_email_regex(
        sender,
        subject,
        clean_body,
        fallback_date=fallback_date,
        default_currency=settings.default_currency,
        learned_rules=learned_rules,
    )
    matched_rule_id: int | None = result.extra.get("matched_rule_id")
    active_model = db.get_setting("openrouter_model", "").strip() or settings.openrouter_model
    today_str = local_today()

    judge_verdict = ""
    judge_reason = ""
    judge_suggested_regex = ""
    judge_model = ""
    judge_tokens = 0
    judge_date = ""
    learned_rule_info: dict[str, Any] | None = None

    # Path A: Regex missed -> LLM fallback + auto-synthesize reusable regex rule
    llm_fallback_on = db.get_setting("llm_fallback_enabled", "1").strip() not in ("0", "false", "no")
    if result.kind == "unknown" and use_llm_fallback and llm_fallback_on and settings.openrouter_api_key:
        llm_res = parse_email_with_openrouter(
            sender, subject, clean_body, settings, fallback_date=fallback_date, model_override=active_model
        )
        result = llm_res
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

    # Path B: Regex matched -> LLM-as-a-Judge (Week 1: 100%; after Week 1: seeded 10/day)
    elif (
        result.kind in ("transaction", "bill")
        and result.parse_method in ("regex", "learned_regex")
        and settings.openrouter_api_key
    ):
        do_judge = False
        reason_sched = ""
        if run_judge is True:
            do_judge, reason_sched = True, "forced_preview"
        elif run_judge is None and not dry_run:
            do_judge, reason_sched = should_run_judge(db, msg_id, today_str=today_str)
        else:
            reason_sched = "skipped_preview"

        if do_judge:
            j = judge_parse_with_openrouter(
                sender,
                subject,
                clean_body,
                result,
                settings,
                fallback_date=fallback_date,
                model_override=active_model,
            )
            judge_verdict = j["verdict"]
            judge_reason = j["reason"] or reason_sched
            judge_suggested_regex = j.get("suggested_regex_update") or ""
            if judge_suggested_regex and judge_verdict == "fail":
                judge_reason = f"{judge_reason} | Regex update: {judge_suggested_regex}"[:240]
            judge_model = j["llm_model"]
            judge_tokens = int(j["llm_tokens"] or 0)
            if judge_verdict in ("pass", "fail"):
                judge_date = today_str
            if not dry_run and matched_rule_id:
                record_rule_outcome(db, matched_rule_id, judge_verdict)
            if judge_verdict == "fail" and j.get("corrected") is not None:
                result = j["corrected"]
                matched_rule_id = None
                if learn_regex and not dry_run and result.kind in ("transaction", "bill"):
                    cand_rule, _, synth_tokens = synthesize_regex_rule_with_openrouter(
                        sender, subject, clean_body, result, settings, model_override=active_model
                    )
                    judge_tokens += synth_tokens
                    if cand_rule:
                        learned_rule_info = verify_and_save_learned_rule(
                            db, cand_rule, sender, subject, clean_body, fallback_date, settings.default_currency, result
                        )
        else:
            judge_verdict = "skipped"
            judge_reason = reason_sched
            if not dry_run and matched_rule_id:
                record_rule_outcome(db, matched_rule_id, "")
    elif not dry_run and matched_rule_id:
        record_rule_outcome(db, matched_rule_id, "")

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
            "judge": {
                "verdict": judge_verdict,
                "reason": judge_reason,
                "suggested_regex_update": judge_suggested_regex,
                "model": judge_model,
                "tokens": judge_tokens,
            }
            if judge_verdict
            else None,
            "learned_rule": learned_rule_info,
        }
        if result.transaction:
            out["transaction"] = result.transaction.__dict__
        if result.bill:
            out["bill"] = result.bill.__dict__
        logger.info(
            "email_parse_preview mailbox=%s email_ts=%s subject=%r kind=%s method=%s rule_id=%s judge=%s tokens=%s",
            mailbox.get("label") if mailbox else (owner_type or "manual"),
            received_at or fallback_date or "unknown",
            subject[:160],
            result.kind,
            result.parse_method or "none",
            matched_rule_id or "-",
            judge_verdict or "-",
            (result.llm_tokens or 0) + (judge_tokens or 0),
        )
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
                "INSERT OR IGNORE INTO email_logs(mailbox_id, message_id, imap_uid, sender, subject, body_preview, received_at, "
                "status, parse_method, matched_rule_id, parsed_json, llm_model, llm_tokens, "
                "judge_verdict, judge_reason, judge_model, judge_tokens, judge_date, detail, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    mailbox_id,
                    msg_id,
                    imap_uid,
                    sender[:160],
                    subject[:200],
                    body_preview,
                    received_at,
                    status,
                    result.parse_method,
                    matched_rule_id,
                    parsed_json_str[:4000],
                    result.llm_model,
                    result.llm_tokens,
                    judge_verdict,
                    judge_reason[:240],
                    judge_model,
                    judge_tokens,
                    judge_date,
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
            "email_parse mailbox=%s email_ts=%s subject=%r status=%s method=%s rule_id=%s judge=%s tokens=%s detail=%r",
            mailbox.get("label") if mailbox else eff_owner_type,
            received_at or fallback_date or "unknown",
            subject[:160],
            status,
            result.parse_method or "none",
            matched_rule_id or "-",
            judge_verdict or "-",
            (result.llm_tokens or 0) + (judge_tokens or 0),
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

        txn_time_val = t.txn_time or ""
        if not txn_time_val and received_at:
            rp = parse_iso_timestamp(received_at)
            if rp:
                from datetime import datetime as _dt
                txn_time_val = _dt.fromtimestamp(rp[1], tz=get_local_tz()).strftime("%H:%M")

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
                    txn_time_val,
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
        transfer_hit = apply_counterparty_transfer_check(db, txn_id)
        transfer_pairs = reconcile_internal_transfers(db)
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
            "judge_verdict": judge_verdict,
            "judge_reason": judge_reason,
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

    # Check if an already-ingested autopay/debit transaction already paid this bill!
    pre_matched = match_all_pending_bills(db, settings)
    with db.read() as conn:
        bill_after = conn.execute("SELECT status FROM bills WHERE id = ?", (bill_id,)).fetchone()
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
            "judge_verdict": judge_verdict,
            "judge_reason": judge_reason,
            "learned_rule": learned_rule_info,
            "email_log_id": log_id,
        }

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
        "matched_rule_id": matched_rule_id,
        "judge_verdict": judge_verdict,
        "judge_reason": judge_reason,
        "learned_rule": learned_rule_info,
        "email_log_id": log_id,
    }


def sync_mailbox(db: Database, settings: Settings, mailbox_id: int) -> dict[str, Any]:
    lock = _get_mailbox_lock(mailbox_id)
    if not lock.acquire(blocking=False):
        return {"ok": True, "mailbox_id": mailbox_id, "skipped_busy": True}
    try:
        return _sync_mailbox_locked(db, settings, mailbox_id)
    finally:
        lock.release()


def _sync_mailbox_locked(db: Database, settings: Settings, mailbox_id: int) -> dict[str, Any]:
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
        since_tok = _imap_since_date(settings.email_start_date)
        search_parts: list[str] = []
        if last_uid > 0:
            search_parts.append(f"UID {last_uid + 1}:*")
        if since_tok:
            search_parts.append(f"SINCE {since_tok}")
        criteria = " ".join(search_parts) if search_parts else "ALL"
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
    run_judge: bool = False,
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
                run_judge=True if run_judge else False,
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
