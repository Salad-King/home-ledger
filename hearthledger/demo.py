from __future__ import annotations

from datetime import date, timedelta

from .auth import hash_password
from .billing import run_daily_bill_reminders
from .config import Settings
from .db import Database, utc_now
from .parser import compute_bill_dedup_hash, compute_txn_dedup_hash


def seed_demo_data(db: Database, settings: Settings, force: bool = False) -> dict[str, int]:
    """Seed realistic couple finance data so the user can explore immediately.

    Creates two accounts: alice / demo1234 and bob / demo1234.
    """
    with db.read() as conn:
        existing_users = conn.execute("SELECT COUNT(*) AS cnt FROM users").fetchone()["cnt"]
    if existing_users > 0 and not force:
        return {"users": 0, "accounts": 0, "transactions": 0, "bills": 0}

    now = utc_now()
    today = date.today()
    cur = settings.default_currency

    def d(days_ago: int) -> str:
        return (today - timedelta(days=days_ago)).isoformat()

    def dfut(days_ahead: int) -> str:
        return (today + timedelta(days=days_ahead)).isoformat()

    with db.write() as conn:
        u1 = conn.execute(
            "INSERT INTO users(username, display_name, email, password_hash, role, default_split_mode, created_at) "
            "VALUES ('alice', 'Alice', 'alice@example.com', ?, 'admin', 'joint_covered', ?)",
            (hash_password("demo1234"), now),
        ).lastrowid
        u2 = conn.execute(
            "INSERT INTO users(username, display_name, email, password_hash, role, default_split_mode, created_at) "
            "VALUES ('bob', 'Bob', 'bob@example.com', ?, 'member', 'joint_covered', ?)",
            (hash_password("demo1234"), now),
        ).lastrowid

        # Accounts: 1 joint bank, 1 joint investment, personal bank/card/investment for each
        a_joint_bank = conn.execute(
            "INSERT INTO accounts(name, institution, account_type, owner_type, owner_user_id, identifier, currency, created_at) "
            "VALUES ('Joint Household', 'HDFC Bank', 'bank', 'joint', NULL, '9012', ?, ?)",
            (cur, now),
        ).lastrowid
        a_joint_inv = conn.execute(
            "INSERT INTO accounts(name, institution, account_type, owner_type, owner_user_id, identifier, currency, created_at) "
            "VALUES ('Joint SIP Index', 'Kuvera', 'investment', 'joint', NULL, 'JNT1', ?, ?)",
            (cur, now),
        ).lastrowid
        a_alice_bank = conn.execute(
            "INSERT INTO accounts(name, institution, account_type, owner_type, owner_user_id, identifier, currency, created_at) "
            "VALUES ('Alice Salary', 'ICICI Bank', 'bank', 'personal', ?, '4421', ?, ?)",
            (u1, cur, now),
        ).lastrowid
        a_alice_cc = conn.execute(
            "INSERT INTO accounts(name, institution, account_type, owner_type, owner_user_id, identifier, currency, created_at) "
            "VALUES ('Alice Regalia CC', 'HDFC Bank', 'credit_card', 'personal', ?, '4321', ?, ?)",
            (u1, cur, now),
        ).lastrowid
        a_alice_inv = conn.execute(
            "INSERT INTO accounts(name, institution, account_type, owner_type, owner_user_id, identifier, currency, created_at) "
            "VALUES ('Alice Equity', 'Zerodha', 'investment', 'personal', ?, 'ZR11', ?, ?)",
            (u1, cur, now),
        ).lastrowid
        a_bob_bank = conn.execute(
            "INSERT INTO accounts(name, institution, account_type, owner_type, owner_user_id, identifier, currency, created_at) "
            "VALUES ('Bob Checking', 'Axis Bank', 'bank', 'personal', ?, '7788', ?, ?)",
            (u2, cur, now),
        ).lastrowid
        a_bob_cc = conn.execute(
            "INSERT INTO accounts(name, institution, account_type, owner_type, owner_user_id, identifier, currency, created_at) "
            "VALUES ('Bob Millennia CC', 'HDFC Bank', 'credit_card', 'personal', ?, '8812', ?, ?)",
            (u2, cur, now),
        ).lastrowid

        txns = [
            # Joint account (visible to both by default)
            (a_joint_bank, None, d(12), 28000.0, "debit", "expense", "Rent & Home", "Apartment Rent", "NEFT rent transfer", "REFJ1", 1, "joint_covered", 100.0),
            (a_joint_bank, None, d(6), 4250.0, "debit", "expense", "Groceries", "BigBasket", "Weekly groceries", "REFJ2", 1, "joint_covered", 100.0),
            (a_joint_bank, None, d(4), 1650.0, "debit", "expense", "Utilities", "ACT Fibernet", "Home broadband", "REFJ3", 1, "joint_covered", 100.0),
            (a_joint_inv, None, d(10), 15000.0, "debit", "investment", "Investments", "Nifty 50 Index SIP", "Monthly joint SIP", "REFJI1", 1, "joint_covered", 100.0),
            # Alice personal (private by default, one marked shared for month-end home expense)
            (a_alice_bank, u1, d(14), 140000.0, "credit", "income", "Salary", "Employer Payroll", "Monthly salary", "REFA1", 0, "joint_covered", 100.0),
            (a_alice_bank, u1, d(11), 25000.0, "debit", "self_transfer", "Transfer", "Joint Household", "Transfer to joint", "REFA2", 0, "joint_covered", 100.0),
            (a_alice_cc, u1, d(3), 3120.0, "debit", "expense", "Groceries", "Blinkit", "Covered home groceries after joint dipped low", "REFA3", 1, "joint_covered", 100.0),
            (a_alice_cc, u1, d(2), 1899.0, "debit", "expense", "Shopping", "Myntra", "Personal sneakers (hidden from Bob)", "REFA4", 0, "joint_covered", 100.0),
            (a_alice_inv, u1, d(5), 20000.0, "debit", "investment", "Investments", "Zerodha Coin SIP", "Personal ELSS SIP", "REFA5", 0, "joint_covered", 100.0),
            # Bob personal (private by default, one shared)
            (a_bob_bank, u2, d(14), 125000.0, "credit", "income", "Salary", "Employer Payroll", "Monthly salary", "REFB1", 0, "joint_covered", 100.0),
            (a_bob_cc, u2, d(1), 1480.0, "debit", "expense", "Dining", "Swiggy", "Dinner for both (personal card)", "REFB2", 1, "joint_covered", 100.0),
            (a_bob_cc, u2, d(2), 699.0, "debit", "expense", "Subscriptions", "Spotify", "Personal plan (hidden from Alice)", "REFB3", 0, "joint_covered", 100.0),
        ]
        for (aid, owner_id, tdate, amt, direction, ctype, cat, merch, desc, ref, shared, smode, pct) in txns:
            dhash = compute_txn_dedup_hash(aid, tdate, amt, direction, merch, ref)
            conn.execute(
                "INSERT OR IGNORE INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                "category_type, category, merchant, description, reference_id, dedup_hash, is_shared, "
                "shared_by_user_id, shared_at, split_mode, home_share_pct, source, parse_method, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'demo', 'manual', ?, ?)",
                (
                    aid, owner_id, tdate, amt, cur, direction, ctype, cat, merch, desc, ref, dhash,
                    shared, owner_id if shared and owner_id else None, now if shared else None,
                    smode, pct, now, now,
                ),
            )

        # Sample bills:
        # 1) Alice's Credit Card — partial (minimum due paid, remaining total still triggers daily alerts!)
        b1_hash = compute_bill_dedup_hash("HDFC Regalia CC 4321", "4321", dfut(2), 24850.0)
        b1_id = conn.execute(
            "INSERT OR IGNORE INTO bills(account_id, biller_name, bill_type, account_identifier, statement_key, "
            "total_amount_due, minimum_amount_due, paid_amount, currency, due_date, assigned_to_user_id, "
            "is_shared, status, source, parse_method, dedup_hash, created_at, updated_at) "
            "VALUES (?, 'HDFC Regalia CC 4321', 'credit_card', '4321', ?, 24850.0, 1245.0, 1245.0, ?, ?, ?, 0, 'partial', 'demo', 'regex', ?, ?, ?)",
            (a_alice_cc, dfut(2)[:7], cur, dfut(2), u1, b1_hash, now, now),
        ).lastrowid
        if b1_id:
            conn.execute(
                "INSERT INTO bill_payments(bill_id, amount, paid_date, note, created_at) VALUES (?, 1245.0, ?, 'Minimum due paid (total still pending!)', ?)",
                (b1_id, d(1), now),
            )

        # 2) Joint Electricity Bill — assigned to Bob (visible to both, Bob gets daily alert)
        b2_hash = compute_bill_dedup_hash("BESCOM Electricity", "BES9921", dfut(4), 3420.0)
        conn.execute(
            "INSERT OR IGNORE INTO bills(account_id, biller_name, bill_type, account_identifier, statement_key, "
            "total_amount_due, minimum_amount_due, paid_amount, currency, due_date, assigned_to_user_id, "
            "is_shared, status, source, parse_method, dedup_hash, created_at, updated_at) "
            "VALUES (?, 'BESCOM Electricity', 'utility', 'BES9921', ?, 3420.0, NULL, 0.0, ?, ?, ?, 1, 'pending', 'demo', 'regex', ?, ?, ?)",
            (a_joint_bank, dfut(4)[:7], cur, dfut(4), u2, b2_hash, now, now),
        )

        # 3) Bob's personal Credit Card — hidden from Alice!
        b3_hash = compute_bill_dedup_hash("HDFC Millennia CC 8812", "8812", dfut(6), 9200.0)
        conn.execute(
            "INSERT OR IGNORE INTO bills(account_id, biller_name, bill_type, account_identifier, statement_key, "
            "total_amount_due, minimum_amount_due, paid_amount, currency, due_date, assigned_to_user_id, "
            "is_shared, status, source, parse_method, dedup_hash, created_at, updated_at) "
            "VALUES (?, 'HDFC Millennia CC 8812', 'credit_card', '8812', ?, 9200.0, 460.0, 0.0, ?, ?, ?, 0, 'pending', 'demo', 'regex', ?, ?, ?)",
            (a_bob_cc, dfut(6)[:7], cur, dfut(6), u2, b3_hash, now, now),
        )

    run_daily_bill_reminders(db, settings, force=True)
    return {"users": 2, "accounts": 7, "transactions": len(txns), "bills": 3}
