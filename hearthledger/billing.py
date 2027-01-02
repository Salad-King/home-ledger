from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta
from typing import Any

from .config import Settings
from .db import Database, local_today, utc_now
from .notifier import deliver_user_alert

logger = logging.getLogger(__name__)
PAYMENT_TOLERANCE = 1.0
AUTOPAY_GRACE_DAYS = 1


def evaluate_autopay_bill(
    bill: dict[str, Any],
    account_balance: float | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    """Decide whether an autopay bill should surface in Bills and trigger reminders.

    Rules:
    - Manual bills (no autopay_date) and paid bills are always visible/standard.
    - Unpaid/partial autopay bills stay hidden while scheduled, EXCEPT when:
      1. Account balance is known and strictly less than the remaining autopay amount (`low_balance`).
      2. Today is beyond `autopay_date + AUTOPAY_GRACE_DAYS` (`autopay_overdue`).
    """
    autopay_raw = (bill.get("autopay_date") or "").strip()[:10]
    if not autopay_raw:
        return {
            "is_autopay": False,
            "actionable": True,
            "state": "paid" if bill.get("status") == "paid" else "manual",
            "reason": "",
            "days_since_autopay": None,
            "account_balance": float(account_balance) if account_balance is not None else None,
        }
    if bill.get("status") == "paid":
        return {
            "is_autopay": True,
            "actionable": True,
            "state": "paid",
            "reason": f"Autopay {autopay_raw}",
            "days_since_autopay": None,
            "account_balance": float(account_balance) if account_balance is not None else None,
        }

    today_dt = today or date.today()
    remaining = round(max(0.0, float(bill.get("total_amount_due") or 0.0) - float(bill.get("paid_amount") or 0.0)), 2)
    bal_f = float(account_balance) if account_balance is not None else None
    days_since: int | None = None
    try:
        ap_dt = date.fromisoformat(autopay_raw)
        days_since = (today_dt - ap_dt).days
    except ValueError:
        ap_dt = None

    if bal_f is not None and bal_f + 1e-6 < remaining:
        return {
            "is_autopay": True,
            "actionable": True,
            "state": "low_balance",
            "reason": (
                f"Low balance ({format_money(bal_f, bill.get('currency') or 'INR')} "
                f"< {format_money(remaining, bill.get('currency') or 'INR')}) for autopay on {autopay_raw}"
            ),
            "days_since_autopay": days_since,
            "account_balance": bal_f,
        }
    if days_since is not None and days_since > AUTOPAY_GRACE_DAYS:
        return {
            "is_autopay": True,
            "actionable": True,
            "state": "autopay_overdue",
            "reason": f"Autopay scheduled for {autopay_raw} has not cleared ({days_since}d past)",
            "days_since_autopay": days_since,
            "account_balance": bal_f,
        }
    return {
        "is_autopay": True,
        "actionable": False,
        "state": "scheduled",
        "reason": f"Autopay scheduled for {autopay_raw}",
        "days_since_autopay": days_since,
        "account_balance": bal_f,
    }


def format_money(amount: float, currency: str = "INR") -> str:
    symbols = {"INR": "₹", "USD": "$", "EUR": "€", "GBP": "£"}
    sym = symbols.get(currency.upper(), f"{currency} ")
    return f"{sym}{amount:,.2f}"


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


def match_transaction_to_bills(
    db: Database,
    txn_id: int,
    settings: Settings,
) -> list[dict[str, Any]]:
    """Check if a newly recorded debit/bill_payment pays down any pending/partial bill.

    CRITICAL: A bill is only marked PAID when cumulative payments >= total_amount_due.
    Paying only the minimum due marks it 'partial' and keeps daily reminders active!
    """
    with db.read() as conn:
        txn = conn.execute(
            """
            SELECT t.*, a.identifier AS acct_identifier, a.owner_type AS acct_owner_type,
                   a.name AS acct_name, a.institution AS acct_institution
            FROM transactions t
            JOIN accounts a ON a.id = t.account_id
            WHERE t.id = ?
            """,
            (txn_id,),
        ).fetchone()
        if not txn or txn["direction"] != "debit":
            return []
        if txn["category_type"] not in ("bill_payment", "expense", "self_transfer"):
            return []

        candidates = conn.execute(
            """
            SELECT * FROM bills
            WHERE status IN ('pending', 'partial')
            ORDER BY due_date ASC
            """
        ).fetchall()

    txn_text = f"{txn['merchant']} {txn['description']}".lower()
    txn_norm = _norm(txn_text)
    txn_date = date.fromisoformat(txn["txn_date"])
    matched: list[dict[str, Any]] = []

    for bill in candidates:
        # Respect ownership: don't match USER1's private bill against USER2's private txn
        if not bill["is_shared"] and bill["assigned_to_user_id"] and txn["owner_user_id"]:
            if bill["assigned_to_user_id"] != txn["owner_user_id"]:
                continue
        if (bill["currency"] or "").upper() != (txn["currency"] or "").upper():
            continue

        # Must be reasonably close to bill creation/cycle (within 45 days before due date)
        try:
            due_dt = date.fromisoformat(bill["due_date"])
            if txn_date < due_dt - timedelta(days=45) or txn_date > due_dt + timedelta(days=30):
                continue
        except ValueError:
            pass

        score = 0
        is_bill_payment = txn["category_type"] == "bill_payment"
        txn_acct_id = _norm(txn["acct_identifier"])
        txn_merchant_norm = _norm(txn["merchant"])
        bill_id_tok = _norm(bill["account_identifier"])
        biller_tokens = [tok for tok in re.split(r"[^a-z0-9]+", bill["biller_name"].lower()) if len(tok) >= 3]
        # Remove generic/corporate words and handle simple plurals (e.g. "clouds" <-> "cloud")
        generic = {
            "credit", "card", "bill", "bank", "loan", "emi", "payment",
            "utility", "subscription", "other", "reminder",
            "ltd", "limited", "pvt", "private", "inc", "corp", "llc", "llp",
        }
        specific_tokens = []
        for t in biller_tokens:
            if t in generic:
                continue
            specific_tokens.append(t)
            if len(t) >= 4 and t.endswith("s"):
                specific_tokens.append(t[:-1])

        # For ordinary expense debits, match biller tokens against merchant (not bank account boilerplate
        # in the description like "debited from Axis Bank A/c XX1708").
        biller_haystack = txn_norm if (is_bill_payment or bill["bill_type"] == "credit_card") else txn_merchant_norm
        biller_hit = bool(specific_tokens and any(tok in biller_haystack for tok in specific_tokens))
        raw_bill_id_hit = bool(bill_id_tok and len(bill_id_tok) >= 3 and bill_id_tok in txn_norm)
        # Never let a debit transaction's OWN source account last-4 satisfy bill matching unless it is
        # an explicit bill_payment; for non-bill-payment expenses, require biller_hit too so random
        # card/bank spends don't clear an unrelated scheduled bill on the same card/account.
        bill_id_hit = raw_bill_id_hit and (
            is_bill_payment
            or (
                bill_id_tok != txn_acct_id
                and (biller_hit or (txn["category_type"] == "self_transfer" and bill["bill_type"] == "credit_card"))
            )
        )

        if bill_id_hit:
            score += 3
        if biller_hit:
            score += 2
        if is_bill_payment:
            score += 1
        # Exact total-amount match on the same account/biller boosts confidence
        if abs(float(txn["amount"]) - float(bill["total_amount_due"])) <= PAYMENT_TOLERANCE:
            score += 1
        elif bill["minimum_amount_due"] and abs(float(txn["amount"]) - float(bill["minimum_amount_due"])) <= PAYMENT_TOLERANCE:
            score += 1

        # Require strong match (explicit bill_payment + id/biller, OR biller + amount/other-account-id)
        if score < 3:
            continue

        # Apply payment to bill
        prev_status = bill["status"]
        with db.write() as conn:
            existing = conn.execute(
                "SELECT id FROM bill_payments WHERE bill_id = ? AND transaction_id = ?",
                (bill["id"], txn_id),
            ).fetchone()
            if existing:
                continue

            now = utc_now()
            conn.execute(
                "INSERT INTO bill_payments(bill_id, transaction_id, amount, paid_date, note, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (bill["id"], txn_id, float(txn["amount"]), txn["txn_date"], f"Auto-matched: {txn['merchant']}", now),
            )
            new_paid = conn.execute(
                "SELECT COALESCE(SUM(amount), 0) AS total FROM bill_payments WHERE bill_id = ?",
                (bill["id"],),
            ).fetchone()["total"]

            total_due = float(bill["total_amount_due"])
            if new_paid >= total_due - PAYMENT_TOLERANCE:
                new_status = "paid"
                paid_at = now
            else:
                new_status = "partial"
                paid_at = None

            conn.execute(
                "UPDATE bills SET paid_amount = ?, status = ?, paid_at = ?, updated_at = ? WHERE id = ?",
                (round(float(new_paid), 2), new_status, paid_at, now, bill["id"]),
            )
            target_user = None
            if bill["assigned_to_user_id"]:
                u = conn.execute("SELECT * FROM users WHERE id = ?", (bill["assigned_to_user_id"],)).fetchone()
                target_user = dict(u) if u else None

        if new_status == "paid" and prev_status != "paid":
            recipient_uid = bill["assigned_to_user_id"] or txn["owner_user_id"]
            if recipient_uid:
                from .gamification import safe_record_gamification

                safe_record_gamification(
                    db,
                    int(recipient_uid),
                    "bill_paid",
                    entity_id=int(bill["id"]),
                    bill_due_date=str(bill["due_date"] or ""),
                    paid_date=str(txn["txn_date"] or ""),
                )

        if target_user:
            remaining = max(0.0, total_due - float(new_paid))
            if new_status == "paid":
                title = f"Paid in full: {bill['biller_name']}"
                msg = (
                    f"Matched payment of {format_money(float(txn['amount']), bill['currency'])} "
                    f"({txn['merchant']}). Total due of {format_money(total_due, bill['currency'])} is cleared — daily alerts stopped."
                )
                alert_type = "bill_paid"
            else:
                title = f"Partial payment: {bill['biller_name']}"
                msg = (
                    f"Recorded {format_money(float(txn['amount']), bill['currency'])} towards "
                    f"{bill['biller_name']}, but {format_money(remaining, bill['currency'])} of the "
                    f"total due ({format_money(total_due, bill['currency'])}) is still unpaid. "
                    f"Daily reminders will continue until paid in full."
                )
                alert_type = "bill_daily"

            delivery = deliver_user_alert(target_user, title, msg, settings, priority="default")
            with db.write() as conn:
                conn.execute(
                    "INSERT INTO alerts(user_id, bill_id, alert_date, alert_type, title, message, delivery_status, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (target_user["id"], bill["id"], local_today(), alert_type, title, msg, delivery, utc_now()),
                )

        matched.append({"bill_id": bill["id"], "biller_name": bill["biller_name"], "status": new_status, "paid_amount": round(float(new_paid), 2)})
        # Stop after matching the first strong bill to avoid applying one payment twice
        break

    return matched


def match_all_pending_bills(db: Database, settings: Settings) -> list[dict[str, Any]]:
    """Scan existing debit transactions against all pending/partial bills.

    Fixes reverse-order arrival (e.g. autopay charged before a bill reminder was parsed)
    and retroactively clears bills paid by matching transactions.
    """
    with db.read() as conn:
        pending_cnt = conn.execute(
            "SELECT COUNT(*) AS cnt FROM bills WHERE status IN ('pending', 'partial')"
        ).fetchone()["cnt"]
        if pending_cnt == 0:
            return []
        txn_ids = [
            int(r["id"])
            for r in conn.execute(
                """
                SELECT id FROM transactions
                WHERE direction = 'debit'
                  AND category_type IN ('bill_payment', 'expense', 'self_transfer')
                ORDER BY txn_date ASC, id ASC
                """
            ).fetchall()
        ]
    all_matched: list[dict[str, Any]] = []
    for tid in txn_ids:
        all_matched.extend(match_transaction_to_bills(db, tid, settings))
    return all_matched


def run_daily_bill_reminders(
    db: Database,
    settings: Settings,
    force: bool = False,
    today_str: str | None = None,
) -> list[dict[str, Any]]:
    """Send daily reminder alerts for unpaid/partial bills strictly to the assigned payer.

    Skips:
    - bills already paid in full
    - bills silenced permanently or snoozed past today
    - bills already alerted today (unless force=True)
    """
    now_dt = datetime.now()
    if not force and now_dt.hour < settings.daily_alert_hour:
        return []

    today = today_str or now_dt.date().isoformat()
    today_date = date.fromisoformat(today)

    with db.read() as conn:
        rows = conn.execute(
            """
            SELECT b.*, a.current_balance AS account_balance,
                   u.username, u.display_name, u.ntfy_topic, u.telegram_chat_id, u.webhook_url
            FROM bills b
            LEFT JOIN accounts a ON a.id = b.account_id
            LEFT JOIN users u ON u.id = b.assigned_to_user_id
            WHERE b.status IN ('pending', 'partial')
            ORDER BY b.due_date ASC
            """
        ).fetchall()

    sent: list[dict[str, Any]] = []
    for row in rows:
        bill = dict(row)
        silenced_until = (bill.get("silenced_until") or "").strip()
        if silenced_until == "forever":
            continue
        if silenced_until:
            try:
                if date.fromisoformat(silenced_until) >= today_date:
                    continue
            except ValueError:
                pass

        ap_eval = evaluate_autopay_bill(bill, bill.get("account_balance"), today=today_date)
        if ap_eval["is_autopay"] and not ap_eval["actionable"]:
            continue

        if not force and bill.get("last_alerted_date") == today:
            continue

        if not bill.get("assigned_to_user_id"):
            continue

        due_date = date.fromisoformat(bill["due_date"])
        days_left = (due_date - today_date).days
        remaining = max(0.0, float(bill["total_amount_due"]) - float(bill["paid_amount"]))
        total_due = float(bill["total_amount_due"])
        cur = bill["currency"]

        if ap_eval["state"] == "low_balance":
            urgency = f"Low balance for autopay on {bill['autopay_date']}"
            priority = "urgent"
        elif ap_eval["state"] == "autopay_overdue":
            urgency = f"Autopay missed ({bill['autopay_date']})"
            priority = "urgent"
        elif days_left < 0:
            urgency = f"OVERDUE by {abs(days_left)} day(s)"
            priority = "urgent"
        elif days_left == 0:
            urgency = "DUE TODAY"
            priority = "urgent"
        elif days_left == 1:
            urgency = "Due tomorrow"
            priority = "high"
        else:
            urgency = f"Due in {days_left} days ({bill['due_date']})"
            priority = "default"

        title = f"Bill Due: {bill['biller_name']} — {format_money(remaining, cur)}"
        if ap_eval["state"] == "low_balance":
            title = f"Low Balance for Autopay: {bill['biller_name']} — {format_money(remaining, cur)}"
        parts = [f"{ap_eval['reason']}." if ap_eval["is_autopay"] and ap_eval["reason"] else f"{urgency}."]
        if float(bill["paid_amount"]) > 0:
            parts.append(
                f"Remaining total balance: {format_money(remaining, cur)} "
                f"(paid {format_money(float(bill['paid_amount']), cur)} of {format_money(total_due, cur)})."
            )
        else:
            parts.append(f"Total amount due: {format_money(total_due, cur)}.")
        if bill.get("minimum_amount_due") is not None:
            parts.append(f"(Ignoring minimum due {format_money(float(bill['minimum_amount_due']), cur)} — reminder stays active until total is paid.)")

        message = " ".join(parts)
        delivery = deliver_user_alert(bill, title, message, settings, priority=priority)
        logger.info(
            "bill_reminder bill_id=%s biller=%r user=%s remaining=%.2f due=%s delivery=%s force=%s",
            bill["id"],
            bill["biller_name"],
            bill.get("username"),
            remaining,
            bill["due_date"],
            delivery,
            force,
        )

        with db.write() as conn:
            conn.execute(
                "INSERT INTO alerts(user_id, bill_id, alert_date, alert_type, title, message, delivery_status, created_at) "
                "VALUES (?, ?, ?, 'bill_daily', ?, ?, ?, ?)",
                (bill["assigned_to_user_id"], bill["id"], today, title, message, delivery, utc_now()),
            )
            conn.execute(
                "UPDATE bills SET last_alerted_date = ?, updated_at = ? WHERE id = ?",
                (today, utc_now(), bill["id"]),
            )

        sent.append(
            {
                "bill_id": bill["id"],
                "biller_name": bill["biller_name"],
                "assigned_to": bill.get("display_name") or bill.get("username"),
                "remaining_due": round(remaining, 2),
                "currency": cur,
                "urgency": urgency,
                "delivery_status": delivery,
            }
        )

    return sent


CC_SETTLEMENT_DAYS = (3, 16)


def run_monthly_cc_settlement_reminders(
    db: Database,
    settings: Settings,
    force: bool = False,
    today_str: str | None = None,
) -> list[dict[str, Any]]:
    """Send a recurring credit card settlement reminder on the 3rd and 16th of every month.

    Sends once per scheduled day per user (strictly listing only that user's own cards
    and joint cards — never exposing the partner's private cards).
    """
    now_dt = datetime.now()
    today = today_str or now_dt.date().isoformat()
    today_date = date.fromisoformat(today)

    if not force:
        if today_date.day not in CC_SETTLEMENT_DAYS:
            return []
        if now_dt.hour < settings.daily_alert_hour:
            return []

    with db.read() as conn:
        users = [dict(r) for r in conn.execute("SELECT * FROM users ORDER BY id ASC").fetchall()]

    sent: list[dict[str, Any]] = []
    for u in users:
        uid = int(u["id"])
        setting_key = f"cc_reminder_last_sent_{uid}"
        if not force and db.get_setting(setting_key, "") == today:
            continue

        with db.read() as conn:
            cards = conn.execute(
                """
                SELECT name, identifier, owner_type
                FROM accounts
                WHERE is_active = 1 AND account_type = 'credit_card'
                  AND (owner_type = 'joint' OR owner_user_id = ?)
                ORDER BY name ASC
                """,
                (uid,),
            ).fetchall()
            cc_bills = conn.execute(
                """
                SELECT biller_name, total_amount_due, paid_amount, currency, due_date
                FROM bills
                WHERE bill_type = 'credit_card'
                  AND status IN ('pending', 'partial')
                  AND (is_shared = 1 OR assigned_to_user_id = ?)
                ORDER BY due_date ASC
                """,
                (uid,),
            ).fetchall()

        if not cards and not cc_bills:
            continue

        card_labels = [
            f"{c['name']} (••{c['identifier']})" if c["identifier"] else c["name"]
            for c in cards
        ]
        title = f"Credit Card Settlement Reminder ({today_date.strftime('%d %b')})"
        parts = ["Time to check and settle your credit card total dues."]
        if card_labels:
            parts.append("Cards: " + ", ".join(card_labels) + ".")
        if cc_bills:
            bill_summary = [
                f"{b['biller_name']}: {format_money(max(0.0, float(b['total_amount_due']) - float(b['paid_amount'])), b['currency'])} (due {b['due_date']})"
                for b in cc_bills
            ]
            parts.append("Tracked unpaid bills: " + "; ".join(bill_summary) + ".")

        message = " ".join(parts)
        delivery = deliver_user_alert(u, title, message, settings, priority="high")
        logger.info(
            "cc_settlement_reminder user=%s date=%s cards=%d unpaid_bills=%d delivery=%s force=%s",
            u["username"],
            today,
            len(cards),
            len(cc_bills),
            delivery,
            force,
        )

        with db.write() as conn:
            conn.execute(
                "INSERT INTO alerts(user_id, bill_id, alert_date, alert_type, title, message, delivery_status, created_at) "
                "VALUES (?, NULL, ?, 'cc_settlement', ?, ?, ?, ?)",
                (uid, today, title, message, delivery, utc_now()),
            )
        db.set_setting(setting_key, today)
        sent.append(
            {
                "user": u.get("display_name") or u["username"],
                "date": today,
                "cards": card_labels,
                "delivery_status": delivery,
            }
        )

    return sent
