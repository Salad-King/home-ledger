from __future__ import annotations

import re
from datetime import date
from typing import Any

from .db import Database, utc_now

AMOUNT_TOLERANCE = 0.01


def _word_hit(needle: str, haystack: str) -> bool:
    clean = (needle or "").strip().lower()
    if len(clean) < 4:
        return False
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(clean)}(?![a-z0-9])", haystack))


def is_internal_counterparty(
    db: Database,
    source_account_id: int,
    merchant: str,
    description: str = "",
    body: str = "",
) -> tuple[bool, str]:
    """Detect if a transaction's counterparty is another self account, joint account, or household user.

    Returns (is_internal, short_reason). Never raises.
    """
    haystack = f"{merchant} {description} {body[:600]}".lower()
    if not haystack.strip():
        return False, ""

    with db.read() as conn:
        other_accounts = conn.execute(
            "SELECT id, name, identifier, owner_type, owner_user_id FROM accounts WHERE is_active = 1 AND id != ?",
            (source_account_id,),
        ).fetchall()
        users = conn.execute(
            "SELECT id, username, display_name, email FROM users"
        ).fetchall()

    # 1. Check merchant/description against OTHER household accounts' last-4 identifier or custom name
    merch_desc = f"{merchant} {description}".lower()
    _generic_card_words = {
        "prime", "select", "rewards", "reward", "basic", "classic", "platinum",
        "titanium", "signature", "infinite", "gold", "silver", "emerald", "coral",
        "rubyx", "sapphiro", "regalia", "millennia", "pulse", "edge", "cashback",
        "wallet", "card", "credit", "debit", "savings", "account", "bank",
    }
    for acct in other_accounts:
        ident = (acct["identifier"] or "").strip()
        # Require exact 4+ char identifier (e.g. '9012', '4421') with non-digit boundary
        if len(ident) >= 4 and _word_hit(ident, haystack):
            # Only treat as transfer when it's not merely echoing the same transaction's source card
            if ident.lower() in merch_desc or re.search(rf"(?:to|from|credited\s+to|debited\s+from|a/c|acct|card|xx|\*)\s*{re.escape(ident.lower())}", haystack):
                return True, f"counterparty_account_id:{ident}"
        acct_name = (acct["name"] or "").strip()
        acct_low = acct_name.lower()
        # Skip single generic card tier names (e.g. "Prime", "Select") so "Prime cut kadugodi" isn't flagged as a transfer
        if len(acct_name) >= 5 and acct_low not in _generic_card_words:
            if (" " in acct_name or len(acct_name) >= 8) and _word_hit(acct_name, merch_desc):
                return True, f"counterparty_account_name:{acct_name}"

    # 2. Check merchant/payee against household users' display names / usernames / email handles
    for u in users:
        for field_val in (u["display_name"], u["username"]):
            tok = (field_val or "").strip()
            if len(tok) >= 4 and _word_hit(tok, merch_desc):
                return True, f"counterparty_user:{tok}"
        email_addr = (u["email"] or "").strip()
        if "@" in email_addr:
            handle = email_addr.split("@", 1)[0]
            if len(handle) >= 5 and _word_hit(handle, merch_desc):
                return True, "counterparty_user_email"

    return False, ""


def apply_counterparty_transfer_check(db: Database, txn_id: int) -> dict[str, Any] | None:
    """If a newly saved transaction's counterparty is a known household account/user, mark it self_transfer."""
    with db.read() as conn:
        txn = conn.execute(
            """
            SELECT t.id, t.account_id, t.category_type, t.merchant, t.description, t.raw_email_id,
                   a.owner_type AS acct_owner_type,
                   e.body_preview
            FROM transactions t
            JOIN accounts a ON a.id = t.account_id
            LEFT JOIN email_logs e ON e.id = t.raw_email_id
            WHERE t.id = ?
            """,
            (txn_id,),
        ).fetchone()
    if not txn:
        return None
    if txn["category_type"] in ("investment", "bill_payment", "self_transfer"):
        return None

    matched, reason = is_internal_counterparty(
        db,
        int(txn["account_id"]),
        txn["merchant"] or "",
        txn["description"] or "",
        txn["body_preview"] or "",
    )
    if not matched:
        return None

    with db.write() as conn:
        conn.execute(
            "UPDATE transactions SET category_type = 'self_transfer', category = 'Transfer', updated_at = ? WHERE id = ?",
            (utc_now(), txn_id),
        )
    return {"transaction_id": txn_id, "reason": reason}


def reconcile_internal_transfers(
    db: Database,
    max_days: int = 2,
    amount_tolerance: float = AMOUNT_TOLERANCE,
) -> list[dict[str, Any]]:
    """Pair matching debit + credit legs across DIFFERENT household accounts (self-self, self-partner, self-joint).

    Both legs are marked `category_type = 'self_transfer'` so neither counts as genuine Spend or Income.
    Privacy-safe: never copies the partner's private account name or merchant into the other user's row.
    """
    with db.read() as conn:
        debits = conn.execute(
            """
            SELECT id, account_id, owner_user_id, txn_date, amount, currency, category_type, transfer_pair_id
            FROM transactions
            WHERE direction = 'debit'
              AND transfer_pair_id IS NULL
              AND category_type IN ('expense', 'self_transfer')
            ORDER BY txn_date ASC, id ASC
            """
        ).fetchall()
        credits = conn.execute(
            """
            SELECT id, account_id, owner_user_id, txn_date, amount, currency, category_type, transfer_pair_id
            FROM transactions
            WHERE direction = 'credit'
              AND transfer_pair_id IS NULL
              AND category_type IN ('income', 'credit', 'self_transfer')
            ORDER BY txn_date ASC, id ASC
            """
        ).fetchall()

    used_credit_ids: set[int] = set()
    pairs: list[dict[str, Any]] = []
    now = utc_now()

    for d in debits:
        try:
            d_date = date.fromisoformat(d["txn_date"])
        except ValueError:
            continue
        best_c = None
        best_gap = max_days + 1
        for c in credits:
            if c["id"] in used_credit_ids:
                continue
            # Must be DIFFERENT accounts (avoids matching a same-account merchant refund as a transfer!)
            if c["account_id"] == d["account_id"]:
                continue
            if (c["currency"] or "").upper() != (d["currency"] or "").upper():
                continue
            if abs(float(c["amount"]) - float(d["amount"])) > amount_tolerance:
                continue
            try:
                c_date = date.fromisoformat(c["txn_date"])
            except ValueError:
                continue
            # Allow slight settlement lag (debit normally <= credit, within ±max_days)
            gap = abs((c_date - d_date).days)
            if gap <= max_days and gap < best_gap:
                best_gap = gap
                best_c = c
        if best_c is None:
            continue

        used_credit_ids.add(int(best_c["id"]))
        if d["owner_user_id"] is None or best_c["owner_user_id"] is None:
            t_kind = "joint"
        elif d["owner_user_id"] == best_c["owner_user_id"]:
            t_kind = "same_user"
        else:
            t_kind = "cross_user"

        with db.write() as conn:
            conn.execute(
                "UPDATE transactions SET category_type = 'self_transfer', category = 'Transfer', "
                "transfer_pair_id = ?, transfer_kind = ?, updated_at = ? WHERE id = ?",
                (int(best_c["id"]), t_kind, now, int(d["id"])),
            )
            conn.execute(
                "UPDATE transactions SET category_type = 'self_transfer', category = 'Transfer', "
                "transfer_pair_id = ?, transfer_kind = ?, updated_at = ? WHERE id = ?",
                (int(d["id"]), t_kind, now, int(best_c["id"])),
            )
        pairs.append(
            {
                "debit_txn_id": int(d["id"]),
                "credit_txn_id": int(best_c["id"]),
                "amount": float(d["amount"]),
                "currency": d["currency"],
                "date_gap_days": best_gap,
                "transfer_kind": t_kind,
                "cross_user": t_kind == "cross_user",
            }
        )

    # Also deduplicate bank debit <-> credit card payment acknowledgment pairs
    card_pairs = reconcile_card_payments(db, max_days=max(max_days, 3), amount_tolerance=amount_tolerance)
    pairs.extend(card_pairs)
    return pairs


CARD_PAYMENT_TEXT_RE = re.compile(
    r"(payment\s+(?:success\s+)?acknowledg|payment\s+received|thank\s+you\s+for\s+(?:your\s+)?payment|"
    r"bill\s+payment|credit\s+card\s+payment|sbi\s+cards?|hdfc\s+card|icici\s+card|axis\s+card|"
    r"amex|american\s+express|cred\s+club|cheq|bbps|card\s+payment)",
    re.IGNORECASE,
)


def reconcile_card_payments(
    db: Database,
    max_days: int = 3,
    amount_tolerance: float = AMOUNT_TOLERANCE,
) -> list[dict[str, Any]]:
    """Deduplicate a bank-to-credit-card bill payment recorded on both the bank and card emails.

    Keeps the bank debit as `bill_payment` (actual cash outflow, excluded from card-purchase spends)
    and converts the card acknowledgment row to a credit `self_transfer` (`transfer_kind = 'card_payment'`)
    so the same payment is never counted twice as two debits.
    """
    with db.read() as conn:
        bank_debits = conn.execute(
            """
            SELECT t.id, t.account_id, t.owner_user_id, t.txn_date, t.amount, t.currency,
                   t.category_type, t.merchant, t.description, a.owner_type
            FROM transactions t
            JOIN accounts a ON a.id = t.account_id
            WHERE a.account_type = 'bank'
              AND t.direction = 'debit'
              AND t.transfer_pair_id IS NULL
              AND t.category_type IN ('expense', 'bill_payment', 'self_transfer')
            ORDER BY t.txn_date ASC, t.id ASC
            """
        ).fetchall()
        card_rows = conn.execute(
            """
            SELECT t.id, t.account_id, t.owner_user_id, t.txn_date, t.amount, t.currency,
                   t.direction, t.category_type, t.merchant, t.description,
                   t.available_balance, t.balance_delta,
                   a.name AS acct_name, a.owner_type
            FROM transactions t
            JOIN accounts a ON a.id = t.account_id
            WHERE a.account_type = 'credit_card'
              AND t.transfer_pair_id IS NULL
              AND t.category_type IN ('bill_payment', 'expense', 'income', 'credit', 'self_transfer')
            ORDER BY t.txn_date ASC, t.id ASC
            """
        ).fetchall()

    used_cards: set[int] = set()
    pairs: list[dict[str, Any]] = []
    now = utc_now()

    for b in bank_debits:
        try:
            b_date = date.fromisoformat(b["txn_date"])
        except ValueError:
            continue
        b_txt = f"{b['merchant'] or ''} {b['description'] or ''}"
        b_looks_card = b["category_type"] == "bill_payment" or bool(CARD_PAYMENT_TEXT_RE.search(b_txt))
        best_c = None
        best_gap = max_days + 1
        for c in card_rows:
            if c["id"] in used_cards:
                continue
            if (c["currency"] or "").upper() != (b["currency"] or "").upper():
                continue
            if abs(float(c["amount"]) - float(b["amount"])) > amount_tolerance:
                continue
            try:
                c_date = date.fromisoformat(c["txn_date"])
            except ValueError:
                continue
            gap = abs((c_date - b_date).days)
            if gap > max_days or gap >= best_gap:
                continue
            c_txt = f"{c['merchant'] or ''} {c['description'] or ''}"
            c_looks_payment = c["category_type"] == "bill_payment" or bool(CARD_PAYMENT_TEXT_RE.search(c_txt))
            # Require strong payment signal on the card ack (or both sides) so normal card swipes never match
            if not c_looks_payment:
                continue
            if not (b_looks_card or (c["owner_user_id"] == b["owner_user_id"])):
                continue
            best_gap = gap
            best_c = c

        if best_c is None:
            continue

        used_cards.add(int(best_c["id"]))
        with db.write() as conn:
            from .imap_sync import _reconcile_txn_balance_change

            card_delta = _reconcile_txn_balance_change(
                conn,
                int(best_c["account_id"]),
                old_balance_delta=best_c["balance_delta"],
                available_balance=best_c["available_balance"],
                new_direction="credit",
                new_category_type="self_transfer",
                new_amount=float(best_c["amount"]),
                new_transfer_kind="card_payment",
                txn_date=str(best_c["txn_date"] or ""),
                allow_initial_apply=False,
            )
            conn.execute(
                "UPDATE transactions SET category_type = 'bill_payment', category = 'Bill Payment', "
                "transfer_pair_id = ?, transfer_kind = 'card_payment', updated_at = ? WHERE id = ?",
                (int(best_c["id"]), now, int(b["id"])),
            )
            conn.execute(
                "UPDATE transactions SET direction = 'credit', category_type = 'self_transfer', "
                "category = 'Card Payment Received', transfer_pair_id = ?, transfer_kind = 'card_payment', "
                "balance_delta = ?, updated_at = ? WHERE id = ?",
                (int(b["id"]), card_delta, now, int(best_c["id"])),
            )
        pairs.append(
            {
                "debit_txn_id": int(b["id"]),
                "credit_txn_id": int(best_c["id"]),
                "amount": float(b["amount"]),
                "currency": b["currency"],
                "date_gap_days": best_gap,
                "transfer_kind": "card_payment",
                "cross_user": b["owner_user_id"] != best_c["owner_user_id"],
            }
        )

    return pairs
