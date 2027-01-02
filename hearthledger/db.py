from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name TEXT NOT NULL,
    email TEXT DEFAULT '',
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'member',
    ntfy_topic TEXT DEFAULT '',
    telegram_chat_id TEXT DEFAULT '',
    webhook_url TEXT DEFAULT '',
    default_split_mode TEXT NOT NULL DEFAULT 'joint_covered',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    institution TEXT DEFAULT '',
    account_type TEXT NOT NULL DEFAULT 'bank',         -- bank | credit_card | investment | wallet
    owner_type TEXT NOT NULL DEFAULT 'personal',       -- personal | joint
    owner_user_id INTEGER,                             -- NULL for joint
    identifier TEXT DEFAULT '',                        -- last 4 digits / alias / matcher token
    currency TEXT NOT NULL DEFAULT 'INR',
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    FOREIGN KEY (owner_user_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS mailboxes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL,
    owner_type TEXT NOT NULL DEFAULT 'personal',       -- personal | joint
    owner_user_id INTEGER,                             -- NULL for joint inbox
    imap_host TEXT NOT NULL,
    imap_port INTEGER NOT NULL DEFAULT 993,
    imap_user TEXT NOT NULL,
    password_env TEXT DEFAULT '',                      -- preferred: env var holding app password
    password_value TEXT DEFAULT '',                    -- optional fallback stored in DB
    folder TEXT NOT NULL DEFAULT 'INBOX',
    subject_filter TEXT DEFAULT '',                    -- optional comma-separated subject keywords
    body_filter TEXT DEFAULT '',                       -- optional comma-separated body keywords
    filter_match TEXT NOT NULL DEFAULT 'any',          -- any | all (when both filters are set)
    use_ssl INTEGER NOT NULL DEFAULT 1,
    default_account_id INTEGER,
    last_uid INTEGER NOT NULL DEFAULT 0,
    last_synced_at TEXT,
    last_error TEXT DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    FOREIGN KEY (owner_user_id) REFERENCES users(id) ON DELETE SET NULL,
    FOREIGN KEY (default_account_id) REFERENCES accounts(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS regex_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'transaction',          -- transaction | bill
    sender_pattern TEXT DEFAULT '',                    -- optional regex matching sender
    match_pattern TEXT NOT NULL,                       -- regex matching subject + body
    patterns_json TEXT NOT NULL,                       -- JSON dict of field -> regex (group 1 or full match)
    fixed_fields_json TEXT NOT NULL DEFAULT '{}',      -- JSON dict of default/fixed fields
    sample_subject TEXT DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    hits INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS email_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mailbox_id INTEGER,
    message_id TEXT NOT NULL,
    imap_uid INTEGER,
    sender TEXT DEFAULT '',
    subject TEXT DEFAULT '',
    body_preview TEXT DEFAULT '',
    received_at TEXT DEFAULT '',
    status TEXT NOT NULL,                              -- parsed_txn | parsed_bill | skipped | failed | duplicate
    parse_method TEXT DEFAULT '',                      -- regex | learned_regex | llm | none
    matched_rule_id INTEGER,
    parsed_json TEXT DEFAULT '',
    llm_model TEXT DEFAULT '',
    llm_tokens INTEGER NOT NULL DEFAULT 0,
    detail TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE(message_id),
    FOREIGN KEY (mailbox_id) REFERENCES mailboxes(id) ON DELETE SET NULL,
    FOREIGN KEY (matched_rule_id) REFERENCES regex_rules(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL,
    owner_user_id INTEGER,                             -- NULL for joint account txns
    txn_date TEXT NOT NULL,                            -- ISO date YYYY-MM-DD
    txn_time TEXT DEFAULT '',                          -- optional HH:MM
    amount REAL NOT NULL,
    currency TEXT NOT NULL DEFAULT 'INR',
    direction TEXT NOT NULL DEFAULT 'debit',           -- debit | credit
    category_type TEXT NOT NULL DEFAULT 'expense',     -- expense | income | investment | self_transfer | bill_payment
    category TEXT NOT NULL DEFAULT 'General',
    merchant TEXT NOT NULL DEFAULT '',
    description TEXT DEFAULT '',
    reference_id TEXT DEFAULT '',
    dedup_hash TEXT NOT NULL UNIQUE,
    is_shared INTEGER NOT NULL DEFAULT 0,              -- 1 = visible to both & counts as home expense
    shared_by_user_id INTEGER,
    shared_at TEXT,
    split_mode TEXT NOT NULL DEFAULT 'joint_covered',  -- joint_covered | split_50_50 | custom
    home_share_pct REAL NOT NULL DEFAULT 100.0,        -- % counted as home expense when shared
    home_share_amount REAL,                            -- optional exact amount counted as home (overrides %)
    source TEXT NOT NULL DEFAULT 'email',              -- email | manual | demo
    parse_method TEXT NOT NULL DEFAULT 'manual',       -- regex | llm | manual
    transfer_pair_id INTEGER,                          -- links paired debit <-> credit internal transfer
    transfer_kind TEXT DEFAULT '',                     -- same_user | cross_user | joint | settlement
    settlement_to_user_id INTEGER,                     -- recipient user when category_type = 'settlement'
    raw_email_id INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE,
    FOREIGN KEY (owner_user_id) REFERENCES users(id) ON DELETE SET NULL,
    FOREIGN KEY (shared_by_user_id) REFERENCES users(id) ON DELETE SET NULL,
    FOREIGN KEY (raw_email_id) REFERENCES email_logs(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_txns_date ON transactions(txn_date DESC);
CREATE INDEX IF NOT EXISTS idx_txns_account ON transactions(account_id);
CREATE INDEX IF NOT EXISTS idx_txns_owner ON transactions(owner_user_id);
CREATE INDEX IF NOT EXISTS idx_txns_shared ON transactions(is_shared);

CREATE TABLE IF NOT EXISTS bills (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER,
    biller_name TEXT NOT NULL,
    bill_type TEXT NOT NULL DEFAULT 'credit_card',     -- credit_card | utility | loan | subscription | other
    account_identifier TEXT DEFAULT '',                -- last 4 / consumer id for payment matching
    statement_key TEXT DEFAULT '',                     -- e.g. 2026-12 for dedup per cycle
    total_amount_due REAL NOT NULL,                    -- MUST be total due, never minimum due
    minimum_amount_due REAL,                           -- stored separately for clarity only
    paid_amount REAL NOT NULL DEFAULT 0.0,
    currency TEXT NOT NULL DEFAULT 'INR',
    due_date TEXT NOT NULL,                            -- YYYY-MM-DD
    autopay_date TEXT DEFAULT '',                      -- YYYY-MM-DD scheduled auto-debit date (empty if manual bill)
    assigned_to_user_id INTEGER,                       -- person who MUST receive daily alerts & pay
    is_shared INTEGER NOT NULL DEFAULT 1,              -- 0 = private personal bill, 1 = visible to both
    status TEXT NOT NULL DEFAULT 'pending',            -- pending | partial | paid | silenced
    silenced_until TEXT,                               -- YYYY-MM-DD or 'forever'
    silenced_reason TEXT DEFAULT '',
    last_alerted_date TEXT,                            -- YYYY-MM-DD (prevents >1 alert/day)
    source TEXT NOT NULL DEFAULT 'email',              -- email | manual | demo
    parse_method TEXT NOT NULL DEFAULT 'manual',
    dedup_hash TEXT NOT NULL UNIQUE,
    raw_email_id INTEGER,
    notes TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    paid_at TEXT,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE SET NULL,
    FOREIGN KEY (assigned_to_user_id) REFERENCES users(id) ON DELETE SET NULL,
    FOREIGN KEY (raw_email_id) REFERENCES email_logs(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_bills_status ON bills(status);
CREATE INDEX IF NOT EXISTS idx_bills_assigned ON bills(assigned_to_user_id);

CREATE TABLE IF NOT EXISTS bill_payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bill_id INTEGER NOT NULL,
    transaction_id INTEGER,
    amount REAL NOT NULL,
    paid_date TEXT NOT NULL,
    note TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE(bill_id, transaction_id),
    FOREIGN KEY (bill_id) REFERENCES bills(id) ON DELETE CASCADE,
    FOREIGN KEY (transaction_id) REFERENCES transactions(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    bill_id INTEGER,
    alert_date TEXT NOT NULL,
    alert_type TEXT NOT NULL DEFAULT 'bill_daily',     -- bill_daily | bill_new | bill_paid | info
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    delivery_status TEXT NOT NULL DEFAULT 'in_app',    -- in_app | sent | failed
    is_read INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (bill_id) REFERENCES bills(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_alerts_user ON alerts(user_id, is_read, created_at DESC);

CREATE TABLE IF NOT EXISTS stories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    notes TEXT DEFAULT '',
    owner_user_id INTEGER NOT NULL,
    is_shared INTEGER NOT NULL DEFAULT 0,              -- 0 = private, 1 = visible to both
    status TEXT NOT NULL DEFAULT 'open',               -- open | settled
    exclude_from_totals INTEGER NOT NULL DEFAULT 1,    -- 1 = pass-through (exclude from spends/income)
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (owner_user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS story_transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    story_id INTEGER NOT NULL,
    transaction_id INTEGER NOT NULL,
    note TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE(story_id, transaction_id),
    FOREIGN KEY (story_id) REFERENCES stories(id) ON DELETE CASCADE,
    FOREIGN KEY (transaction_id) REFERENCES transactions(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_story_txns_story ON story_transactions(story_id);
CREATE INDEX IF NOT EXISTS idx_story_txns_txn ON story_transactions(transaction_id);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS timeline_visits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    start_epoch INTEGER NOT NULL,
    end_epoch INTEGER NOT NULL,
    lat REAL NOT NULL,
    lng REAL NOT NULL,
    semantic_type TEXT DEFAULT '',
    place_id TEXT DEFAULT '',
    place_label TEXT DEFAULT '',
    probability REAL DEFAULT 0.0,
    source TEXT NOT NULL DEFAULT 'android_timeline',
    dedup_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_timeline_user_epoch ON timeline_visits(user_id, start_epoch, end_epoch);

CREATE TABLE IF NOT EXISTS saved_places (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    label TEXT NOT NULL,
    lat REAL NOT NULL,
    lng REAL NOT NULL,
    radius_m REAL NOT NULL DEFAULT 150.0,
    place_id TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_saved_places_user ON saved_places(user_id);

CREATE TABLE IF NOT EXISTS splits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    transaction_id INTEGER NOT NULL UNIQUE,
    paid_by_user_id INTEGER,
    split_type TEXT NOT NULL DEFAULT 'equal_50_50',   -- equal_50_50 | custom_pct | exact_amount | shares
    total_amount REAL NOT NULL,
    currency TEXT NOT NULL DEFAULT 'INR',
    note TEXT DEFAULT '',
    is_settled INTEGER NOT NULL DEFAULT 0,
    settled_at TEXT,
    created_by_user_id INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (transaction_id) REFERENCES transactions(id) ON DELETE CASCADE,
    FOREIGN KEY (paid_by_user_id) REFERENCES users(id) ON DELETE SET NULL,
    FOREIGN KEY (created_by_user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS split_participants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    split_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    input_value REAL NOT NULL,
    owed_amount REAL NOT NULL,
    UNIQUE(split_id, user_id),
    FOREIGN KEY (split_id) REFERENCES splits(id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_splits_txn ON splits(transaction_id);
CREATE INDEX IF NOT EXISTS idx_split_parts_user ON split_participants(user_id);

CREATE TABLE IF NOT EXISTS email_templates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    template_hash TEXT NOT NULL UNIQUE,
    sender_domain TEXT NOT NULL DEFAULT '',
    skeleton TEXT NOT NULL,
    sample_subject TEXT DEFAULT '',
    regex_rule_id INTEGER,
    hits INTEGER NOT NULL DEFAULT 0,
    pass_count INTEGER NOT NULL DEFAULT 0,
    fail_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'learning',           -- learning | finalized
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (regex_rule_id) REFERENCES regex_rules(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_email_templates_domain ON email_templates(sender_domain);

CREATE TABLE IF NOT EXISTS llm_examples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sender_email TEXT NOT NULL,                        -- normalized exact From address
    sender_domain TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL DEFAULT '',
    subject_pattern TEXT NOT NULL DEFAULT '',          -- optional substring to disambiguate templates
    processing_context TEXT NOT NULL DEFAULT '',       -- e.g. Previous balance / Credit limit
    sample_email TEXT NOT NULL,
    expected_json TEXT NOT NULL,                       -- validated JSON matching app schema
    enabled INTEGER NOT NULL DEFAULT 1,
    source TEXT NOT NULL DEFAULT 'seed',               -- seed | manual | admin_review
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(sender_email, subject_pattern)
);

CREATE INDEX IF NOT EXISTS idx_llm_examples_sender ON llm_examples(sender_email);

CREATE TABLE IF NOT EXISTS card_aliases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    alias_key TEXT NOT NULL UNIQUE,                    -- identifier|owner_user_id|is_shared
    identifier TEXT NOT NULL,                          -- last 4 digits of unseen/virtual/tokenized card
    account_id INTEGER,                                -- NULL = unlinked; user maps to an account
    institution TEXT DEFAULT '',
    sample_merchant TEXT DEFAULT '',
    sample_subject TEXT DEFAULT '',
    owner_user_id INTEGER,                             -- NULL for joint/shared mailbox detections
    is_shared INTEGER NOT NULL DEFAULT 0,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE SET NULL,
    FOREIGN KEY (owner_user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_card_aliases_ident ON card_aliases(identifier);
CREATE INDEX IF NOT EXISTS idx_card_aliases_owner ON card_aliases(owner_user_id, is_shared);

CREATE TABLE IF NOT EXISTS merchant_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pattern TEXT NOT NULL,
    category TEXT DEFAULT '',
    category_type TEXT DEFAULT '',
    is_shared INTEGER,
    owner_user_id INTEGER,
    hits INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (owner_user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS budgets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_user_id INTEGER,
    scope TEXT NOT NULL DEFAULT 'home',
    category TEXT NOT NULL,
    categories TEXT DEFAULT '',
    monthly_limit REAL NOT NULL,
    currency TEXT NOT NULL DEFAULT 'INR',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(scope, owner_user_id, category),
    FOREIGN KEY (owner_user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS account_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL,
    month TEXT NOT NULL,
    balance REAL NOT NULL,
    currency TEXT NOT NULL DEFAULT 'INR',
    source TEXT NOT NULL DEFAULT 'auto',
    updated_at TEXT NOT NULL,
    UNIQUE(account_id, month),
    FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS fx_rates (
    currency TEXT PRIMARY KEY,
    rate_to_base REAL NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS budget_alerts_sent (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    budget_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    month TEXT NOT NULL,
    threshold INTEGER NOT NULL,
    sent_at TEXT NOT NULL,
    UNIQUE(budget_id, user_id, month, threshold),
    FOREIGN KEY (budget_id) REFERENCES budgets(id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS portfolio_holdings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    source TEXT NOT NULL DEFAULT 'indstocks',
    security_id TEXT DEFAULT '',
    symbol TEXT NOT NULL,
    isin TEXT DEFAULT '',
    quantity REAL NOT NULL DEFAULT 0,
    avg_price REAL NOT NULL DEFAULT 0,
    invested_amount REAL NOT NULL DEFAULT 0,
    ltp REAL,
    current_value REAL NOT NULL DEFAULT 0,
    pnl REAL NOT NULL DEFAULT 0,
    pnl_pct REAL NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'INR',
    synced_at TEXT NOT NULL,
    UNIQUE(user_id, source, symbol),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS deposits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    deposit_type TEXT NOT NULL,
    bank_name TEXT NOT NULL,
    label TEXT DEFAULT '',
    principal REAL NOT NULL,
    interest_rate REAL NOT NULL DEFAULT 0,
    compounding TEXT NOT NULL DEFAULT 'quarterly',
    start_date TEXT NOT NULL,
    maturity_date TEXT NOT NULL,
    currency TEXT NOT NULL DEFAULT 'INR',
    auto_renew INTEGER NOT NULL DEFAULT 0,
    notes TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS portfolio_daily_snapshots (
    user_id INTEGER NOT NULL,
    snap_date TEXT NOT NULL,
    in_value_base REAL NOT NULL DEFAULT 0,
    us_value_base REAL NOT NULL DEFAULT 0,
    mf_value_base REAL NOT NULL DEFAULT 0,
    crypto_value_base REAL NOT NULL DEFAULT 0,
    total_invested_base REAL NOT NULL DEFAULT 0,
    total_value_base REAL NOT NULL DEFAULT 0,
    total_pnl_base REAL NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'INR',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (user_id, snap_date),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS gamification_state (
    user_id INTEGER PRIMARY KEY,
    total_xp INTEGER NOT NULL DEFAULT 0,
    checkin_streak INTEGER NOT NULL DEFAULT 0,
    longest_checkin_streak INTEGER NOT NULL DEFAULT 0,
    last_checkin_date TEXT DEFAULT '',
    review_zero_streak INTEGER NOT NULL DEFAULT 0,
    last_review_zero_date TEXT DEFAULT '',
    ontime_bill_streak INTEGER NOT NULL DEFAULT 0,
    longest_bill_streak INTEGER NOT NULL DEFAULT 0,
    under_budget_streak INTEGER NOT NULL DEFAULT 0,
    longest_under_budget_streak INTEGER NOT NULL DEFAULT 0,
    last_budget_eval_month TEXT DEFAULT '',
    motion_mode TEXT NOT NULL DEFAULT 'full',          -- full | reduced
    sound_enabled INTEGER NOT NULL DEFAULT 0,          -- 0 | 1 (opt-in)
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS gamification_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    event_type TEXT NOT NULL,                          -- checkin | bill_paid | bill_ontime | split_settled | review_item | review_zero | snapshot | market_sync | quest_complete | badge_unlock | challenge_complete
    xp INTEGER NOT NULL,
    label TEXT NOT NULL,
    dedup_key TEXT NOT NULL UNIQUE,
    meta_json TEXT DEFAULT '{}',
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_gami_events_user ON gamification_events(user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS gamification_badges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    badge_key TEXT NOT NULL,
    unlocked_at TEXT NOT NULL,
    UNIQUE(user_id, badge_key),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS home_challenges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    month TEXT NOT NULL,                               -- YYYY-MM
    title TEXT NOT NULL,
    metric TEXT NOT NULL DEFAULT 'home_spend_cap',     -- home_spend_cap | shared_bills_paid | shared_txn_target
    target_value REAL NOT NULL,
    reward_xp INTEGER NOT NULL DEFAULT 75,
    created_by_user_id INTEGER,
    is_completed INTEGER NOT NULL DEFAULT 0,
    completed_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (created_by_user_id) REFERENCES users(id) ON DELETE SET NULL
);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def local_today() -> str:
    return datetime.now().date().isoformat()


class Database:
    def __init__(self, path: Path | str) -> None:
        self.path = str(path)
        self._local = threading.local()
        self._write_lock = threading.RLock()
        self._conns: list[sqlite3.Connection] = []
        self.init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=30.0, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 5000")
            self._local.conn = conn
            self._conns.append(conn)
        return conn

    def close(self) -> None:
        for conn in self._conns:
            try:
                conn.close()
            except Exception:
                pass
        self._conns.clear()
        if hasattr(self._local, "conn"):
            delattr(self._local, "conn")

    def init_schema(self) -> None:
        with self._write_lock:
            conn = self._connect()
            conn.executescript(SCHEMA_SQL)
            # Safe additive migrations for existing DB files
            self._ensure_column(conn, "mailboxes", "subject_filter", "TEXT DEFAULT ''")
            self._ensure_column(conn, "mailboxes", "body_filter", "TEXT DEFAULT ''")
            self._ensure_column(conn, "mailboxes", "filter_match", "TEXT NOT NULL DEFAULT 'any'")
            self._ensure_column(conn, "email_logs", "body_preview", "TEXT DEFAULT ''")
            self._ensure_column(conn, "email_logs", "matched_rule_id", "INTEGER")
            self._ensure_column(conn, "email_logs", "parsed_json", "TEXT DEFAULT ''")
            self._ensure_column(conn, "transactions", "transfer_pair_id", "INTEGER")
            self._ensure_column(conn, "transactions", "transfer_kind", "TEXT DEFAULT ''")
            self._ensure_column(conn, "transactions", "settlement_to_user_id", "INTEGER")
            self._ensure_column(conn, "transactions", "home_share_amount", "REAL")
            self._ensure_column(conn, "transactions", "location_lat", "REAL")
            self._ensure_column(conn, "transactions", "location_lng", "REAL")
            self._ensure_column(conn, "transactions", "location_label", "TEXT DEFAULT ''")
            self._ensure_column(conn, "transactions", "location_semantic_type", "TEXT DEFAULT ''")
            self._ensure_column(conn, "transactions", "location_place_id", "TEXT DEFAULT ''")
            self._ensure_column(conn, "transactions", "location_match_type", "TEXT DEFAULT ''")
            self._ensure_column(conn, "transactions", "location_offset_min", "INTEGER")
            self._ensure_column(conn, "transactions", "location_visit_id", "INTEGER")
            self._ensure_column(conn, "transactions", "location_visit_user_id", "INTEGER")
            self._ensure_column(conn, "transactions", "notes", "TEXT DEFAULT ''")
            self._ensure_column(conn, "transactions", "available_balance", "REAL")
            self._ensure_column(conn, "transactions", "txn_ts", "TEXT DEFAULT ''")
            self._ensure_column(conn, "transactions", "balance_delta", "REAL")
            self._ensure_column(conn, "transactions", "tags", "TEXT DEFAULT ''")
            self._ensure_column(conn, "splits", "is_settled", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(conn, "splits", "settled_at", "TEXT")
            self._ensure_column(conn, "accounts", "current_balance", "REAL")
            self._ensure_column(conn, "accounts", "credit_limit", "REAL")
            self._ensure_column(conn, "accounts", "balance_updated_at", "TEXT")
            self._ensure_column(conn, "email_logs", "raw_body", "TEXT DEFAULT ''")
            self._ensure_column(conn, "email_logs", "needs_review", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(conn, "email_logs", "review_reason", "TEXT DEFAULT ''")
            self._ensure_column(conn, "email_logs", "example_matched_id", "INTEGER")
            self._ensure_column(conn, "email_logs", "linked_txn_id", "INTEGER")
            self._ensure_column(conn, "email_logs", "linked_bill_id", "INTEGER")
            self._ensure_column(conn, "portfolio_daily_snapshots", "crypto_value_base", "REAL NOT NULL DEFAULT 0")
            self._ensure_column(conn, "budgets", "categories", "TEXT DEFAULT ''")
            self._ensure_column(conn, "bills", "autopay_date", "TEXT DEFAULT ''")
            conn.execute(
                "UPDATE transactions SET merchant = 'Merchant NA' WHERE LOWER(TRIM(merchant)) IN ('unknown', 'unkown')"
            )
            conn.commit()
        try:
            from .examples import seed_default_examples

            seed_default_examples(self)
        except Exception:
            pass

    @staticmethod
    def _ensure_column(conn: sqlite3.Connection, table: str, column: str, col_def: str) -> None:
        cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_def}")

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        yield self._connect()

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        with self._write_lock:
            conn = self._connect()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def get_setting(self, key: str, default: str = "") -> str:
        with self.read() as conn:
            row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self.write() as conn:
            conn.execute(
                "INSERT INTO app_settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
