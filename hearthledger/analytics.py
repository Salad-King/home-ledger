from __future__ import annotations

from datetime import date, datetime
from typing import Any

from .db import Database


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
                    COALESCE(SUM(CASE WHEN category_type = 'income' AND direction = 'credit' THEN amount ELSE 0 END), 0) AS income,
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
                    "spends": round(float(agg["spends"]), 2),
                    "investments": round(float(agg["investments"]), 2),
                    "income": round(float(agg["income"]), 2),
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
                COALESCE(SUM(CASE WHEN t.category_type = 'investment' AND t.direction = 'debit' THEN t.amount ELSE 0 END), 0) AS investments,
                COALESCE(SUM(CASE WHEN t.category_type = 'income' AND t.direction = 'credit' THEN t.amount ELSE 0 END), 0) AS income,
                COALESCE(SUM(CASE WHEN t.is_shared = 1 AND t.category_type IN ('expense', 'bill_payment') AND t.direction = 'debit'
                    THEN COALESCE(t.home_share_amount, t.amount * (t.home_share_pct / 100.0)) ELSE 0 END), 0) AS shared_to_home
            FROM transactions t
            JOIN accounts a ON a.id = t.account_id
            WHERE a.owner_type = 'personal' AND a.owner_user_id = ? AND t.txn_date LIKE ?{t_excl}
            """,
            (user_id, month_like),
        ).fetchone()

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

        return {
            "month": ym,
            "personal": {
                "spends": round(float(personal_agg["spends"]), 2),
                "investments": round(float(personal_agg["investments"]), 2),
                "income": round(float(personal_agg["income"]), 2),
                "shared_to_home": round(float(personal_agg["shared_to_home"]), 2),
            },
            "home": {
                "total_expenses": round(total_home_expenses, 2),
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
