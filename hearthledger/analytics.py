from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta
from typing import Any

from .db import Database

INCOME_SHIFT_DAYS = 7


def income_date_window(ym: str, shift_days: int = INCOME_SHIFT_DAYS) -> tuple[str, str]:
    """Return inclusive (start_iso, end_iso) for income assigned to month `ym`.

    Indian payroll typically credits salary in the last week of the previous
    month, so the last `shift_days` (default 7) of `M-1` count toward `M`, and
    the last `shift_days` of `M` roll forward to `M+1` (zero gaps, zero overlaps).
    """
    y, m = int(ym[:4]), int(ym[5:7])
    prev_y, prev_m = (y - 1, 12) if m == 1 else (y, m - 1)
    prev_last = date(prev_y, prev_m, calendar.monthrange(prev_y, prev_m)[1])
    cur_last = date(y, m, calendar.monthrange(y, m)[1])
    start = prev_last - timedelta(days=shift_days - 1)
    end = cur_last - timedelta(days=shift_days)
    return start.isoformat(), end.isoformat()


def current_month() -> str:
    return datetime.now().strftime("%Y-%m")


def get_dashboard_summary(db: Database, user_id: int, month: str | None = None) -> dict[str, Any]:
    """Compute privacy-safe dashboard totals for the logged-in user.

    Strict visibility invariant:
    - Personal accounts & transactions belonging to the partner with is_shared = 0
      are NEVER included in any list or aggregate returned here.
    - Joint accounts & transactions are visible to both users by default.
    - Any personal transaction with is_shared = 1 counts toward Home Expenses
      and Month-End Reconciliation for both users.
    """
    ym = month or current_month()
    month_like = f"{ym}%"
    inc_start, inc_end = income_date_window(ym)

    with db.read() as conn:
        users = {
            int(r["id"]): {"id": int(r["id"]), "username": r["username"], "display_name": r["display_name"]}
            for r in conn.execute("SELECT id, username, display_name FROM users ORDER BY id ASC").fetchall()
        }

        # Exclude transactions only for stories the user explicitly marked exclude_from_totals = 1
        excluded_ids = {
            int(r["transaction_id"])
            for r in conn.execute(
                """
                SELECT DISTINCT st.transaction_id
                FROM story_transactions st
                JOIN stories s ON s.id = st.story_id
                WHERE s.exclude_from_totals = 1
                """
            ).fetchall()
        }
        excl_clause = ""
        if excluded_ids:
            excl_clause = " AND id NOT IN (" + ",".join(str(i) for i in excluded_ids) + ")"

        # Only fetch accounts visible to this user (joint + own personal)
        visible_accounts = conn.execute(
            """
            SELECT * FROM accounts
            WHERE is_active = 1 AND (owner_type = 'joint' OR owner_user_id = ?)
            ORDER BY CASE WHEN owner_type = 'joint' THEN 0 ELSE 1 END, name ASC
            """,
            (user_id,),
        ).fetchall()

        per_account: list[dict[str, Any]] = []
        for acct in visible_accounts:
            agg = conn.execute(
                f"""
                SELECT
                    COALESCE(SUM(CASE WHEN category_type = 'expense' AND direction = 'debit' THEN amount ELSE 0 END), 0) AS spends,
                    COALESCE(SUM(CASE WHEN category_type = 'investment' AND direction = 'debit' THEN amount ELSE 0 END), 0) AS investments,
                    COALESCE(SUM(CASE WHEN category_type = 'bill_payment' AND direction = 'debit' THEN amount ELSE 0 END), 0) AS bill_payments,
                    COALESCE(SUM(CASE WHEN category_type = 'self_transfer' AND direction = 'debit' THEN amount ELSE 0 END), 0) AS transfers_out,
                    COALESCE(SUM(CASE WHEN is_shared = 1 AND category_type = 'expense' AND direction = 'debit'
                        THEN COALESCE(home_share_amount, amount * (home_share_pct / 100.0)) ELSE 0 END), 0) AS shared_home_spend,
                    COUNT(*) AS txn_count
                FROM transactions
                WHERE account_id = ? AND txn_date LIKE ?{excl_clause}
                """,
                (acct["id"], month_like),
            ).fetchone()
            acct_income = float(
                conn.execute(
                    f"""
                    SELECT COALESCE(SUM(amount), 0) AS inc
                    FROM transactions
                    WHERE account_id = ? AND category_type = 'income' AND direction = 'credit'
                      AND txn_date >= ? AND txn_date <= ?{excl_clause}
                    """,
                    (acct["id"], inc_start, inc_end),
                ).fetchone()["inc"]
            )
            last_payment_date = None
            days_since_payment = None
            payment_health = "none"
            if acct["account_type"] == "credit_card":
                lp_txn = conn.execute(
                    """
                    SELECT MAX(txn_date) AS dt
                    FROM transactions
                    WHERE account_id = ?
                      AND (
                        category_type = 'bill_payment'
                        OR (COALESCE(transfer_kind, '') = 'card_payment' AND direction = 'credit')
                        OR (direction = 'credit' AND (
                            LOWER(merchant) LIKE '%payment%' OR LOWER(description) LIKE '%payment%'
                            OR LOWER(description) LIKE '%acknowledg%' OR LOWER(merchant) LIKE '%bbps%'
                            OR LOWER(merchant) LIKE '%cred%' OR LOWER(description) LIKE '%thank you%'
                        ))
                      )
                    """,
                    (acct["id"],),
                ).fetchone()["dt"]
                lp_bill = conn.execute(
                    """
                    SELECT MAX(bp.paid_date) AS dt
                    FROM bill_payments bp
                    JOIN bills b ON b.id = bp.bill_id
                    WHERE b.account_id = ?
                    """,
                    (acct["id"],),
                ).fetchone()["dt"]
                candidates_dt = [d for d in (lp_txn, lp_bill) if d]
                if candidates_dt:
                    last_payment_date = max(candidates_dt)
                    try:
                        days_since_payment = max(0, (date.today() - date.fromisoformat(last_payment_date)).days)
                        if days_since_payment <= 15:
                            payment_health = "green"
                        elif days_since_payment > 20:
                            payment_health = "red"
                        else:
                            payment_health = "amber"
                    except ValueError:
                        days_since_payment = None
                else:
                    # No payment recorded yet: check earliest spend date on this card so active unpaid cards get highlighted!
                    first_spend = conn.execute(
                        """
                        SELECT MIN(txn_date) AS dt
                        FROM transactions
                        WHERE account_id = ? AND direction = 'debit' AND category_type = 'expense'
                        """,
                        (acct["id"],),
                    ).fetchone()["dt"]
                    if first_spend:
                        try:
                            age = max(0, (date.today() - date.fromisoformat(first_spend)).days)
                            days_since_payment = age
                            payment_health = "red" if age > 20 else "amber"
                        except ValueError:
                            payment_health = "amber"

            per_account.append(
                {
                    "id": acct["id"],
                    "name": acct["name"],
                    "institution": acct["institution"],
                    "account_type": acct["account_type"],
                    "owner_type": acct["owner_type"],
                    "owner_user_id": acct["owner_user_id"],
                    "identifier": acct["identifier"],
                    "currency": acct["currency"],
                    "current_balance": acct["current_balance"],
                    "credit_limit": acct["credit_limit"],
                    "balance_updated_at": acct["balance_updated_at"] or "",
                    "spends": round(float(agg["spends"]), 2),
                    "investments": round(float(agg["investments"]), 2),
                    "income": round(acct_income, 2),
                    "bill_payments": round(float(agg["bill_payments"]), 2),
                    "transfers_out": round(float(agg["transfers_out"]), 2),
                    "shared_home_spend": round(float(agg["shared_home_spend"]), 2),
                    "txn_count": int(agg["txn_count"]),
                    "last_payment_date": last_payment_date,
                    "days_since_payment": days_since_payment,
                    "payment_health": payment_health,
                }
            )

        t_excl = ""
        if excluded_ids:
            t_excl = " AND t.id NOT IN (" + ",".join(str(i) for i in excluded_ids) + ")"

        # Personal totals (strictly current user's personal accounts)
        personal_agg = conn.execute(
            f"""
            SELECT
                COALESCE(SUM(CASE WHEN t.category_type = 'expense' AND t.direction = 'debit' THEN t.amount ELSE 0 END), 0) AS spends,
                COALESCE(SUM(CASE WHEN t.category_type = 'refunded' AND t.direction = 'credit' THEN t.amount ELSE 0 END), 0) AS refunds,
                COALESCE(SUM(CASE WHEN t.category_type = 'credit' AND t.direction = 'credit' THEN t.amount ELSE 0 END), 0) AS other_credits,
                COALESCE(SUM(CASE WHEN t.category_type = 'investment' AND t.direction = 'debit' THEN t.amount ELSE 0 END), 0) AS investments,
                COALESCE(SUM(CASE WHEN t.is_shared = 1 AND t.category_type IN ('expense', 'bill_payment') AND t.direction = 'debit'
                    THEN COALESCE(t.home_share_amount, t.amount * (t.home_share_pct / 100.0)) ELSE 0 END), 0) AS shared_to_home
            FROM transactions t
            JOIN accounts a ON a.id = t.account_id
            WHERE a.owner_type = 'personal' AND a.owner_user_id = ? AND t.txn_date LIKE ?{t_excl}
            """,
            (user_id, month_like),
        ).fetchone()
        personal_income_val = float(
            conn.execute(
                f"""
                SELECT COALESCE(SUM(t.amount), 0) AS inc
                FROM transactions t
                JOIN accounts a ON a.id = t.account_id
                WHERE a.owner_type = 'personal' AND a.owner_user_id = ?
                  AND t.category_type = 'income' AND t.direction = 'credit'
                  AND t.txn_date >= ? AND t.txn_date <= ?{t_excl}
                """,
                (user_id, inc_start, inc_end),
            ).fetchone()["inc"]
        )

        # Home / Shared totals (ALL joint account spends + ANY personal txn marked is_shared = 1)
        shared_txns = conn.execute(
            f"""
            SELECT t.amount, t.category_type, t.category, t.direction, t.owner_user_id,
                   t.split_mode, t.home_share_pct, t.home_share_amount, a.owner_type AS acct_owner_type
            FROM transactions t
            JOIN accounts a ON a.id = t.account_id
            WHERE t.txn_date LIKE ?
              AND t.direction = 'debit'
              AND t.category_type IN ('expense', 'bill_payment')
              AND (a.owner_type = 'joint' OR t.is_shared = 1){t_excl}
            """,
            (month_like,),
        ).fetchall()

        joint_spend = 0.0
        joint_investments = float(
            conn.execute(
                """
                SELECT COALESCE(SUM(t.amount), 0) AS inv
                FROM transactions t
                JOIN accounts a ON a.id = t.account_id
                WHERE a.owner_type = 'joint' AND t.category_type = 'investment'
                  AND t.direction = 'debit' AND t.txn_date LIKE ?
                """,
                (month_like,),
            ).fetchone()["inv"]
        )
        paid_from_personal: dict[int, float] = {uid: 0.0 for uid in users}
        category_totals: dict[str, float] = {}

        for row in shared_txns:
            effective = (
                float(row["home_share_amount"])
                if row["home_share_amount"] is not None
                else float(row["amount"]) * (float(row["home_share_pct"]) / 100.0)
            )
            cat = row["category"] or "General"
            # Avoid counting bill_payment twice in expense breakdown if user prefers, track separately in home total only for expense
            if row["category_type"] == "expense":
                category_totals[cat] = category_totals.get(cat, 0.0) + effective
                if row["acct_owner_type"] == "joint":
                    joint_spend += effective
                elif row["owner_user_id"] is not None:
                    uid = int(row["owner_user_id"])
                    paid_from_personal[uid] = paid_from_personal.get(uid, 0.0) + effective
            elif row["category_type"] == "bill_payment" and row["acct_owner_type"] == "personal" and row["owner_user_id"] is not None:
                uid = int(row["owner_user_id"])
                paid_from_personal[uid] = paid_from_personal.get(uid, 0.0) + effective

        total_personal_covered = sum(paid_from_personal.values())
        total_home_expenses = joint_spend + total_personal_covered

        borrowed_row = conn.execute(
            """
            SELECT COALESCE(SUM(amount), 0) AS total
            FROM transactions t
            JOIN accounts a ON a.id = t.account_id
            WHERE t.txn_date LIKE ?
              AND t.category_type = 'borrowed'
              AND t.direction = 'debit'
              AND (a.owner_type = 'joint' OR t.owner_user_id = ? OR t.is_shared = 1)
            """,
            (month_like, user_id),
        ).fetchone()
        borrowed_total = float(borrowed_row["total"] or 0.0)

        # Compute simple 2-person month-end settlement for personal-covered home expenses
        user_ids = sorted(users.keys())
        settlement_lines: list[dict[str, Any]] = []
        contributions: list[dict[str, Any]] = []
        for uid in user_ids:
            contributions.append(
                {
                    "user_id": uid,
                    "display_name": users[uid]["display_name"],
                    "paid_from_personal": round(paid_from_personal.get(uid, 0.0), 2),
                }
            )
        # Subtract recorded inter-user settlements (excluded from spends, settle Month-End balance!)
        settlement_rows = conn.execute(
            """
            SELECT owner_user_id, settlement_to_user_id, amount
            FROM transactions
            WHERE txn_date LIKE ?
              AND category_type = 'settlement'
              AND direction = 'debit'
              AND owner_user_id IS NOT NULL
              AND settlement_to_user_id IS NOT NULL
            """,
            (month_like,),
        ).fetchall()
        settlement_adjust: dict[tuple[int, int], float] = {}
        settlements_total = 0.0
        for srow in settlement_rows:
            fu = int(srow["owner_user_id"])
            tu = int(srow["settlement_to_user_id"])
            amt = float(srow["amount"])
            settlement_adjust[(fu, tu)] = settlement_adjust.get((fu, tu), 0.0) + amt
            settlements_total += amt

        if len(user_ids) == 2:
            u1, u2 = user_ids[0], user_ids[1]
            p1 = paid_from_personal.get(u1, 0.0)
            p2 = paid_from_personal.get(u2, 0.0)
            # Positive diff means u2 owes u1; u2->u1 settlements reduce diff, u1->u2 settlements increase diff
            settled_u2_to_u1 = settlement_adjust.get((u2, u1), 0.0)
            settled_u1_to_u2 = settlement_adjust.get((u1, u2), 0.0)
            diff = round(((p1 - p2) / 2.0) - settled_u2_to_u1 + settled_u1_to_u2, 2)
            if diff > 0.01:
                settlement_lines.append(
                    {
                        "from_user_id": u2,
                        "from_name": users[u2]["display_name"],
                        "to_user_id": u1,
                        "to_name": users[u1]["display_name"],
                        "amount": diff,
                        "summary": f"{users[u2]['display_name']} owes {users[u1]['display_name']}",
                    }
                )
            elif diff < -0.01:
                settlement_lines.append(
                    {
                        "from_user_id": u1,
                        "from_name": users[u1]["display_name"],
                        "to_user_id": u2,
                        "to_name": users[u2]["display_name"],
                        "amount": abs(diff),
                        "summary": f"{users[u1]['display_name']} owes {users[u2]['display_name']}",
                    }
                )

        # Upcoming/overdue bills visible to this user
        bills_agg = conn.execute(
            """
            SELECT
                COUNT(*) AS pending_count,
                COALESCE(SUM(total_amount_due - paid_amount), 0) AS total_remaining
            FROM bills
            WHERE status IN ('pending', 'partial')
              AND (is_shared = 1 OR assigned_to_user_id = ?)
            """,
            (user_id,),
        ).fetchone()

        my_alerts_due = conn.execute(
            """
            SELECT COUNT(*) AS cnt
            FROM bills
            WHERE status IN ('pending', 'partial')
              AND assigned_to_user_id = ?
              AND (silenced_until IS NULL OR silenced_until = '' OR (silenced_until != 'forever' AND silenced_until < date('now')))
            """,
            (user_id,),
        ).fetchone()["cnt"]

        unread_alerts = conn.execute(
            "SELECT COUNT(*) AS cnt FROM alerts WHERE user_id = ? AND is_read = 0",
            (user_id,),
        ).fetchone()["cnt"]

        categories_sorted = [
            {"category": k, "amount": round(v, 2)}
            for k, v in sorted(category_totals.items(), key=lambda kv: kv[1], reverse=True)
        ]

        home_refunds = float(
            conn.execute(
                f"""
                SELECT COALESCE(SUM(t.amount), 0) AS ref
                FROM transactions t JOIN accounts a ON a.id = t.account_id
                WHERE (a.owner_type = 'joint' OR t.is_shared = 1)
                  AND t.category_type = 'refunded' AND t.direction = 'credit'
                  AND t.txn_date LIKE ?{t_excl}
                """,
                (month_like,),
            ).fetchone()["ref"]
        )
        p_spends = float(personal_agg["spends"])
        p_refunds = float(personal_agg["refunds"])
        p_other_cred = float(personal_agg["other_credits"])
        p_inv = float(personal_agg["investments"])
        p_inc = personal_income_val
        p_net_spend = max(0.0, p_spends - p_refunds)
        p_savings = p_inc - p_net_spend - p_inv
        p_savings_rate = round((p_savings / p_inc) * 100.0, 1) if p_inc > 0 else 0.0

        return {
            "month": ym,
            "income_window": {"start": inc_start, "end": inc_end},
            "personal": {
                "spends": round(p_spends, 2),
                "refunds": round(p_refunds, 2),
                "other_credits": round(p_other_cred, 2),
                "net_spend": round(p_net_spend, 2),
                "investments": round(p_inv, 2),
                "income": round(p_inc, 2),
                "savings": round(p_savings, 2),
                "savings_rate_pct": p_savings_rate,
                "shared_to_home": round(float(personal_agg["shared_to_home"]), 2),
            },
            "home": {
                "total_expenses": round(total_home_expenses, 2),
                "refunds": round(home_refunds, 2),
                "net_expenses": round(max(0.0, total_home_expenses - home_refunds), 2),
                "joint_spend": round(joint_spend, 2),
                "personal_covered": round(total_personal_covered, 2),
                "joint_investments": round(joint_investments, 2),
                "settlements_total": round(settlements_total, 2),
                "borrowed_total": round(borrowed_total, 2),
                "contributions": contributions,
                "settlement": settlement_lines,
                "by_category": categories_sorted,
            },
            "bills": {
                "pending_count": int(bills_agg["pending_count"]),
                "total_remaining": round(float(bills_agg["total_remaining"]), 2),
                "my_active_reminders": int(my_alerts_due),
                "unread_alerts": int(unread_alerts),
            },
            "accounts": per_account,
        }


def get_dashboard_breakdown(
    db: Database,
    user_id: int,
    metric: str,
    month: str | None = None,
) -> dict[str, Any]:
    """Return the exact individual transactions/bills that sum to a Dashboard stat card."""
    ym = month or current_month()
    month_like = f"{ym}%"
    inc_start, inc_end = income_date_window(ym)
    key = (metric or "").strip().lower()
    if key not in ("home", "personal_spends", "investments", "bills"):
        raise ValueError(f"Unsupported metric: {metric}")

    from .timeline import get_local_tz, parse_iso_timestamp

    local_tz = get_local_tz()

    def _fmt_time(txn_time: str | None, received_at: str | None) -> str:
        raw = (txn_time or "").strip()
        if raw:
            return raw
        if received_at:
            rp = parse_iso_timestamp(received_at)
            if rp:
                return datetime.fromtimestamp(rp[1], tz=local_tz).strftime("%H:%M")
        return ""

    with db.read() as conn:
        excluded_ids = {
            int(r["transaction_id"])
            for r in conn.execute(
                """
                SELECT DISTINCT st.transaction_id
                FROM story_transactions st
                JOIN stories s ON s.id = st.story_id
                WHERE s.exclude_from_totals = 1
                """
            ).fetchall()
        }
        t_excl = ""
        if excluded_ids:
            t_excl = " AND t.id NOT IN (" + ",".join(str(i) for i in excluded_ids) + ")"

        if key == "bills":
            rows = conn.execute(
                """
                SELECT b.id, b.biller_name, b.due_date, b.total_amount_due, b.paid_amount,
                       b.currency, b.status, b.is_shared, b.assigned_to_user_id,
                       u.display_name AS assigned_name, a.name AS account_name
                FROM bills b
                LEFT JOIN users u ON u.id = b.assigned_to_user_id
                LEFT JOIN accounts a ON a.id = b.account_id
                WHERE b.status IN ('pending', 'partial')
                  AND (b.is_shared = 1 OR b.assigned_to_user_id = ?)
                ORDER BY b.due_date ASC, b.id DESC
                """,
                (user_id,),
            ).fetchall()
            items = []
            total = 0.0
            for r in rows:
                rem = round(max(0.0, float(r["total_amount_due"]) - float(r["paid_amount"])), 2)
                total = round(total + rem, 2)
                items.append(
                    {
                        "id": int(r["id"]),
                        "biller_name": r["biller_name"],
                        "due_date": r["due_date"],
                        "total_amount_due": float(r["total_amount_due"]),
                        "paid_amount": float(r["paid_amount"]),
                        "remaining_due": rem,
                        "currency": r["currency"] or "INR",
                        "status": r["status"],
                        "assigned_name": r["assigned_name"] or "Unassigned",
                        "account_name": r["account_name"] or "",
                    }
                )
            return {"metric": key, "month": ym, "title": "Unpaid Bills (Total Due)", "total": total, "items": items}

        if key == "home":
            rows = conn.execute(
                f"""
                SELECT t.id, t.txn_date, t.txn_time, t.amount, t.currency, t.category_type,
                       t.category, t.merchant, t.description, t.notes, t.split_mode,
                       t.home_share_pct, t.home_share_amount, t.owner_user_id,
                       a.name AS account_name, a.identifier AS account_identifier,
                       a.owner_type AS acct_owner_type, u.display_name AS owner_name,
                       e.received_at AS email_received_at
                FROM transactions t
                JOIN accounts a ON a.id = t.account_id
                LEFT JOIN users u ON u.id = t.owner_user_id
                LEFT JOIN email_logs e ON e.id = t.raw_email_id
                WHERE t.txn_date LIKE ?
                  AND t.direction = 'debit'
                  AND t.category_type IN ('expense', 'bill_payment')
                  AND (a.owner_type = 'joint' OR t.is_shared = 1){t_excl}
                ORDER BY t.txn_date DESC, t.id DESC
                """,
                (month_like,),
            ).fetchall()
            items = []
            total = 0.0
            for r in rows:
                # Mirror get_dashboard_summary() exact inclusion rule
                if r["category_type"] == "bill_payment" and r["acct_owner_type"] != "personal":
                    continue
                if r["category_type"] == "bill_payment" and r["owner_user_id"] is None:
                    continue
                counted = (
                    float(r["home_share_amount"])
                    if r["home_share_amount"] is not None
                    else float(r["amount"]) * (float(r["home_share_pct"]) / 100.0)
                )
                counted = round(counted, 2)
                total = round(total + counted, 2)
                items.append(
                    {
                        "id": int(r["id"]),
                        "txn_date": r["txn_date"],
                        "txn_time": _fmt_time(r["txn_time"], r["email_received_at"]),
                        "merchant": r["merchant"],
                        "category": r["category"] or "General",
                        "category_type": r["category_type"],
                        "account_name": r["account_name"],
                        "account_identifier": r["account_identifier"] or "",
                        "scope": "Joint" if r["acct_owner_type"] == "joint" else f"Personal ({r['owner_name'] or 'Shared'})",
                        "notes": r["notes"] or "",
                        "original_amount": round(float(r["amount"]), 2),
                        "counted_amount": counted,
                        "currency": r["currency"] or "INR",
                    }
                )
            return {"metric": key, "month": ym, "title": "Home Expenses (Shared)", "total": total, "items": items}

        if key == "personal_spends":
            rows = conn.execute(
                f"""
                SELECT t.id, t.txn_date, t.txn_time, t.amount, t.currency, t.category_type,
                       t.category, t.merchant, t.description, t.notes, t.is_shared,
                       t.home_share_pct, t.home_share_amount,
                       a.name AS account_name, a.identifier AS account_identifier,
                       e.received_at AS email_received_at
                FROM transactions t
                JOIN accounts a ON a.id = t.account_id
                LEFT JOIN email_logs e ON e.id = t.raw_email_id
                WHERE a.owner_type = 'personal'
                  AND a.owner_user_id = ?
                  AND t.txn_date LIKE ?
                  AND t.category_type = 'expense'
                  AND t.direction = 'debit'{t_excl}
                ORDER BY t.txn_date DESC, t.id DESC
                """,
                (user_id, month_like),
            ).fetchall()
            items = []
            total = 0.0
            for r in rows:
                amt = round(float(r["amount"]), 2)
                total = round(total + amt, 2)
                items.append(
                    {
                        "id": int(r["id"]),
                        "txn_date": r["txn_date"],
                        "txn_time": _fmt_time(r["txn_time"], r["email_received_at"]),
                        "merchant": r["merchant"],
                        "category": r["category"] or "General",
                        "category_type": r["category_type"],
                        "account_name": r["account_name"],
                        "account_identifier": r["account_identifier"] or "",
                        "scope": "Shared to Home" if r["is_shared"] else "Personal",
                        "notes": r["notes"] or "",
                        "original_amount": amt,
                        "counted_amount": amt,
                        "currency": r["currency"] or "INR",
                    }
                )
            return {"metric": key, "month": ym, "title": "My Personal Spends", "total": total, "items": items}

        # key == "investments"
        rows_personal = conn.execute(
            f"""
            SELECT t.id, t.txn_date, t.txn_time, t.amount, t.currency, t.category_type,
                   t.category, t.merchant, t.notes, a.name AS account_name,
                   a.identifier AS account_identifier, a.owner_type AS acct_owner_type,
                   e.received_at AS email_received_at
            FROM transactions t
            JOIN accounts a ON a.id = t.account_id
            LEFT JOIN email_logs e ON e.id = t.raw_email_id
            WHERE a.owner_type = 'personal'
              AND a.owner_user_id = ?
              AND t.txn_date LIKE ?
              AND t.category_type = 'investment'
              AND t.direction = 'debit'{t_excl}
            ORDER BY t.txn_date DESC, t.id DESC
            """,
            (user_id, month_like),
        ).fetchall()
        rows_joint = conn.execute(
            """
            SELECT t.id, t.txn_date, t.txn_time, t.amount, t.currency, t.category_type,
                   t.category, t.merchant, t.notes, a.name AS account_name,
                   a.identifier AS account_identifier, a.owner_type AS acct_owner_type,
                   e.received_at AS email_received_at
            FROM transactions t
            JOIN accounts a ON a.id = t.account_id
            LEFT JOIN email_logs e ON e.id = t.raw_email_id
            WHERE a.owner_type = 'joint'
              AND t.txn_date LIKE ?
              AND t.category_type = 'investment'
              AND t.direction = 'debit'
            ORDER BY t.txn_date DESC, t.id DESC
            """,
            (month_like,),
        ).fetchall()
        combined = list(rows_personal) + list(rows_joint)
        combined.sort(key=lambda r: (r["txn_date"], int(r["id"])), reverse=True)
        items = []
        total = 0.0
        for r in combined:
            amt = round(float(r["amount"]), 2)
            total = round(total + amt, 2)
            items.append(
                {
                    "id": int(r["id"]),
                    "txn_date": r["txn_date"],
                    "txn_time": _fmt_time(r["txn_time"], r["email_received_at"]),
                    "merchant": r["merchant"],
                    "category": r["category"] or "Investments",
                    "category_type": r["category_type"],
                    "account_name": r["account_name"],
                    "account_identifier": r["account_identifier"] or "",
                    "scope": "Joint" if r["acct_owner_type"] == "joint" else "Personal",
                    "notes": r["notes"] or "",
                    "original_amount": amt,
                    "counted_amount": amt,
                    "currency": r["currency"] or "INR",
                }
            )
        return {"metric": key, "month": ym, "title": "Investments This Month", "total": total, "items": items}
