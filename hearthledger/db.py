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
    judge_pass INTEGER NOT NULL DEFAULT 0,
    judge_fail INTEGER NOT NULL DEFAULT 0,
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
    judge_verdict TEXT DEFAULT '',                     -- pass | fail | skipped | ''
    judge_reason TEXT DEFAULT '',
    judge_model TEXT DEFAULT '',
    judge_tokens INTEGER NOT NULL DEFAULT 0,
    judge_date TEXT DEFAULT '',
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
    source TEXT NOT NULL DEFAULT 'email',              -- email | manual | demo
    parse_method TEXT NOT NULL DEFAULT 'manual',       -- regex | llm | manual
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

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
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
            self._ensure_column(conn, "email_logs", "judge_verdict", "TEXT DEFAULT ''")
            self._ensure_column(conn, "email_logs", "judge_reason", "TEXT DEFAULT ''")
            self._ensure_column(conn, "email_logs", "judge_model", "TEXT DEFAULT ''")
            self._ensure_column(conn, "email_logs", "judge_tokens", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(conn, "email_logs", "judge_date", "TEXT DEFAULT ''")
            conn.commit()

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
