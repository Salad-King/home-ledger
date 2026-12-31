from __future__ import annotations

from typing import Any

from .db import Database, utc_now

VALID_SPLIT_TYPES = ("equal_50_50", "custom_pct", "exact_amount", "shares")
SUM_TOLERANCE = 0.05


def compute_split_shares(
    total_amount: float,
    split_type: str,
    participants: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Compute exact rounded owed_amount per participant so shares sum strictly to total_amount."""
    total = round(float(total_amount or 0.0), 2)
    if total <= 0:
        raise ValueError("Transaction total must be positive")
    if split_type not in VALID_SPLIT_TYPES:
        raise ValueError(f"Unsupported split_type: {split_type}")
    if not participants:
        raise ValueError("At least one participant is required")

    # Deduplicate by user_id while preserving order
    seen: set[int] = set()
    clean: list[tuple[int, float]] = []
    for p in participants:
        try:
            uid = int(p["user_id"])
        except (KeyError, TypeError, ValueError):
            raise ValueError("Each participant must include a valid user_id")
        if uid in seen:
            continue
        seen.add(uid)
        raw_val = p.get("value", 0)
        try:
            val = float(raw_val) if raw_val not in (None, "") else 0.0
        except (TypeError, ValueError):
            raise ValueError("Participant split values must be numeric")
        if val < 0:
            raise ValueError("Split values cannot be negative")
        clean.append((uid, val))

    if not clean:
        raise ValueError("At least one participant is required")

    raw_owed: list[tuple[int, float, float]] = []  # (uid, input_value, owed_exact)

    if split_type == "equal_50_50":
        each_pct = round(100.0 / len(clean), 2)
        each_amt = total / len(clean)
        for uid, _ in clean:
            raw_owed.append((uid, each_pct, each_amt))

    elif split_type == "custom_pct":
        pct_sum = sum(v for _, v in clean)
        if abs(pct_sum - 100.0) > SUM_TOLERANCE:
            raise ValueError(f"Custom percentages must add up to 100% (currently {pct_sum:.2f}%)")
        for uid, pct in clean:
            raw_owed.append((uid, round(pct, 2), total * (pct / 100.0)))

    elif split_type == "exact_amount":
        amt_sum = sum(v for _, v in clean)
        if abs(amt_sum - total) > SUM_TOLERANCE:
            raise ValueError(f"Exact amounts must add up to {total:.2f} (currently {amt_sum:.2f})")
        for uid, amt in clean:
            raw_owed.append((uid, round(amt, 2), amt))

    elif split_type == "shares":
        total_shares = sum(v for _, v in clean)
        if total_shares <= 0:
            raise ValueError("Total shares must be greater than 0")
        for uid, sh in clean:
            raw_owed.append((uid, round(sh, 4), total * (sh / total_shares)))

    # Round cleanly to 2 decimals and put any rounding remainder (<= a few paise) on the last non-zero participant
    rounded: list[dict[str, Any]] = []
    running = 0.0
    for uid, inp, exact in raw_owed:
        owed = round(exact, 2)
        running = round(running + owed, 2)
        rounded.append({"user_id": uid, "input_value": inp, "owed_amount": owed})

    diff = round(total - running, 2)
    if abs(diff) > 0:
        for item in reversed(rounded):
            if item["owed_amount"] > 0 or item is rounded[-1]:
                item["owed_amount"] = round(max(0.0, item["owed_amount"] + diff), 2)
                break

    return rounded


def upsert_transaction_split(
    db: Database,
    txn_id: int,
    actor_user_id: int,
    split_type: str,
    participants: list[dict[str, Any]],
    paid_by_user_id: int | None = None,
    note: str = "",
) -> dict[str, Any]:
    with db.read() as conn:
        txn = conn.execute(
            """
            SELECT t.*, a.owner_type AS acct_owner_type
            FROM transactions t
            JOIN accounts a ON a.id = t.account_id
            WHERE t.id = ?
            """,
            (txn_id,),
        ).fetchone()
    if not txn:
        raise LookupError("Transaction not found")
    if txn["acct_owner_type"] == "personal" and txn["owner_user_id"] != actor_user_id:
        raise LookupError("Transaction not found")

    total = round(float(txn["amount"]), 2)
    computed = compute_split_shares(total, split_type, participants)

    # Validate participant user IDs exist
    with db.read() as conn:
        valid_uids = {int(r["id"]) for r in conn.execute("SELECT id FROM users").fetchall()}
    for c in computed:
        if c["user_id"] not in valid_uids:
            raise ValueError(f"Unknown user_id: {c['user_id']}")

    eff_payer = paid_by_user_id if (paid_by_user_id and int(paid_by_user_id) in valid_uids) else txn["owner_user_id"]
    now = utc_now()
    clean_note = (note or "").strip()[:300]

    with db.write() as conn:
        existing = conn.execute("SELECT id FROM splits WHERE transaction_id = ?", (txn_id,)).fetchone()
        if existing:
            split_id = int(existing["id"])
            conn.execute(
                "UPDATE splits SET paid_by_user_id = ?, split_type = ?, total_amount = ?, currency = ?, "
                "note = ?, updated_at = ? WHERE id = ?",
                (eff_payer, split_type, total, txn["currency"] or "INR", clean_note, now, split_id),
            )
            conn.execute("DELETE FROM split_participants WHERE split_id = ?", (split_id,))
        else:
            split_id = int(
                conn.execute(
                    "INSERT INTO splits(transaction_id, paid_by_user_id, split_type, total_amount, currency, "
                    "note, created_by_user_id, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (txn_id, eff_payer, split_type, total, txn["currency"] or "INR", clean_note, actor_user_id, now, now),
                ).lastrowid
            )
        for c in computed:
            conn.execute(
                "INSERT INTO split_participants(split_id, user_id, input_value, owed_amount) VALUES (?, ?, ?, ?)",
                (split_id, c["user_id"], c["input_value"], c["owed_amount"]),
            )
        # Ensure personal transaction becomes visible to partner when added to a split (locations stay private!)
        if txn["acct_owner_type"] == "personal" and len(computed) > 0:
            # Compute home_share_amount = portion owed by users other than the owner (or full if shared)
            conn.execute(
                "UPDATE transactions SET is_shared = 1, shared_by_user_id = COALESCE(shared_by_user_id, ?), "
                "shared_at = COALESCE(shared_at, ?), updated_at = ? WHERE id = ?",
                (actor_user_id, now, now, txn_id),
            )

    return {
        "id": split_id,
        "transaction_id": txn_id,
        "paid_by_user_id": eff_payer,
        "split_type": split_type,
        "total_amount": total,
        "currency": txn["currency"] or "INR",
        "note": clean_note,
        "participants": computed,
    }


def delete_transaction_split(db: Database, txn_id: int, actor_user_id: int) -> bool:
    with db.read() as conn:
        row = conn.execute(
            """
            SELECT s.id, s.created_by_user_id, t.owner_user_id, a.owner_type AS acct_owner_type
            FROM splits s
            JOIN transactions t ON t.id = s.transaction_id
            JOIN accounts a ON a.id = t.account_id
            WHERE s.transaction_id = ?
            """,
            (txn_id,),
        ).fetchone()
    if not row:
        return False
    if row["acct_owner_type"] == "personal" and row["owner_user_id"] != actor_user_id and row["created_by_user_id"] != actor_user_id:
        raise LookupError("Split not found")
    with db.write() as conn:
        conn.execute("DELETE FROM splits WHERE id = ?", (int(row["id"]),))
    return True


def get_splits_for_transactions(db: Database, txn_ids: list[int], user_id: int) -> dict[int, dict[str, Any]]:
    """Return split metadata keyed by transaction_id for listing badges & modal prefill."""
    if not txn_ids:
        return {}
    placeholders = ",".join("?" for _ in txn_ids)
    with db.read() as conn:
        srows = conn.execute(
            f"""
            SELECT s.*
            FROM splits s
            WHERE s.transaction_id IN ({placeholders})
            """,
            txn_ids,
        ).fetchall()
        if not srows:
            return {}
        split_ids = [int(r["id"]) for r in srows]
        sp_ph = ",".join("?" for _ in split_ids)
        prows = conn.execute(
            f"""
            SELECT sp.*, u.display_name, u.username
            FROM split_participants sp
            JOIN users u ON u.id = sp.user_id
            WHERE sp.split_id IN ({sp_ph})
            ORDER BY sp.user_id ASC
            """,
            split_ids,
        ).fetchall()
    parts_by_split: dict[int, list[dict[str, Any]]] = {}
    for pr in prows:
        parts_by_split.setdefault(int(pr["split_id"]), []).append(
            {
                "user_id": int(pr["user_id"]),
                "display_name": pr["display_name"] or pr["username"],
                "input_value": float(pr["input_value"]),
                "owed_amount": float(pr["owed_amount"]),
            }
        )
    out: dict[int, dict[str, Any]] = {}
    for sr in srows:
        parts = parts_by_split.get(int(sr["id"]), [])
        # Privacy: only return split if user participates, created it, paid it, or it's shared
        part_uids = {p["user_id"] for p in parts}
        if user_id not in part_uids and sr["created_by_user_id"] != user_id and sr["paid_by_user_id"] != user_id:
            continue
        out[int(sr["transaction_id"])] = {
            "id": int(sr["id"]),
            "split_type": sr["split_type"],
            "paid_by_user_id": sr["paid_by_user_id"],
            "total_amount": float(sr["total_amount"]),
            "currency": sr["currency"] or "INR",
            "note": sr["note"] or "",
            "participants": parts,
        }
    return out


def get_splits_overview(db: Database, user_id: int, month: str | None = None) -> dict[str, Any]:
    """Return all splits visible to user_id with net balances and settle-up lines."""
    ym = (month or "").strip()
    if ym == "all":
        ym = ""
    where = [
        """(
            s.created_by_user_id = ?
            OR s.paid_by_user_id = ?
            OR a.owner_type = 'joint'
            OR EXISTS (SELECT 1 FROM split_participants sp2 WHERE sp2.split_id = s.id AND sp2.user_id = ?)
        )"""
    ]
    params: list[Any] = [user_id, user_id, user_id]
    if ym:
        # Include all splits from the selected month PLUS any unsettled splits carried over from earlier months
        month_start = f"{ym}-01"
        where.append("(t.txn_date LIKE ? OR (COALESCE(s.is_settled, 0) = 0 AND t.txn_date < ?))")
        params.extend([f"{ym}%", month_start])

    with db.read() as conn:
        users = {
            int(r["id"]): {"id": int(r["id"]), "display_name": r["display_name"] or r["username"]}
            for r in conn.execute("SELECT id, username, display_name FROM users ORDER BY id ASC").fetchall()
        }
        rows = conn.execute(
            f"""
            SELECT s.*, t.txn_date, t.txn_time, t.merchant, t.description, t.notes AS txn_notes,
                   t.category, t.owner_user_id, a.name AS account_name,
                   a.identifier AS account_identifier, a.owner_type AS acct_owner_type
            FROM splits s
            JOIN transactions t ON t.id = s.transaction_id
            JOIN accounts a ON a.id = t.account_id
            WHERE {' AND '.join(where)}
            ORDER BY t.txn_date DESC, s.id DESC
            """,
            params,
        ).fetchall()

        split_ids = [int(r["id"]) for r in rows]
        parts_by_split: dict[int, list[dict[str, Any]]] = {}
        if split_ids:
            ph = ",".join("?" for _ in split_ids)
            for pr in conn.execute(
                f"""
                SELECT sp.*, u.display_name, u.username
                FROM split_participants sp
                JOIN users u ON u.id = sp.user_id
                WHERE sp.split_id IN ({ph})
                ORDER BY sp.user_id ASC
                """,
                split_ids,
            ).fetchall():
                parts_by_split.setdefault(int(pr["split_id"]), []).append(
                    {
                        "user_id": int(pr["user_id"]),
                        "display_name": pr["display_name"] or pr["username"],
                        "input_value": float(pr["input_value"]),
                        "owed_amount": float(pr["owed_amount"]),
                    }
                )

    paid_totals: dict[int, float] = {uid: 0.0 for uid in users}
    owed_totals: dict[int, float] = {uid: 0.0 for uid in users}
    total_volume = 0.0
    unsettled_count = 0
    carried_over_count = 0
    items: list[dict[str, Any]] = []

    for r in rows:
        sid = int(r["id"])
        parts = parts_by_split.get(sid, [])
        total = float(r["total_amount"])
        is_settled = bool(r["is_settled"])
        carried_over = bool(ym and not is_settled and (r["txn_date"] or "") < f"{ym}-01")
        total_volume = round(total_volume + total, 2)
        if not is_settled:
            unsettled_count += 1
        if carried_over:
            carried_over_count += 1
        payer_id = int(r["paid_by_user_id"]) if r["paid_by_user_id"] is not None else None
        # Only unsettled splits contribute to the running owed balance
        if not is_settled:
            if payer_id is not None and payer_id in paid_totals:
                paid_totals[payer_id] = round(paid_totals[payer_id] + total, 2)
            for p in parts:
                uid = p["user_id"]
                if uid in owed_totals:
                    owed_totals[uid] = round(owed_totals[uid] + p["owed_amount"], 2)

        # Per-split balance impact (explains clearly how this row contributes to Settle Up)
        row_debtors = []
        row_creditors = []
        for p in parts:
            uid = p["user_id"]
            p_paid = total if (payer_id is not None and uid == payer_id) else 0.0
            p_net = round(p_paid - p["owed_amount"], 2)
            if p_net < -0.01:
                row_debtors.append((uid, p["display_name"], -p_net))
            elif p_net > 0.01:
                row_creditors.append((uid, p["display_name"], p_net))
        if row_debtors and row_creditors:
            impact_from_uid = row_debtors[0][0]
            impact_to_uid = row_creditors[0][0]
            impact_text = f"{row_debtors[0][1]} owes {row_creditors[0][1]}"
            impact_amount = round(min(row_debtors[0][2], row_creditors[0][2]), 2)
        else:
            impact_from_uid = None
            impact_to_uid = None
            impact_text = "No balance owed"
            impact_amount = 0.0

        items.append(
            {
                "id": sid,
                "transaction_id": int(r["transaction_id"]),
                "txn_date": r["txn_date"],
                "txn_time": r["txn_time"] or "",
                "merchant": r["merchant"],
                "description": r["description"] or "",
                "txn_notes": r["txn_notes"] or "",
                "category": r["category"] or "General",
                "account_name": r["account_name"],
                "account_identifier": r["account_identifier"] or "",
                "acct_owner_type": r["acct_owner_type"],
                "owner_user_id": r["owner_user_id"],
                "owner_name": users[int(r["owner_user_id"])]["display_name"] if r["owner_user_id"] is not None and int(r["owner_user_id"]) in users else "Joint",
                "split_type": r["split_type"],
                "paid_by_user_id": payer_id,
                "paid_by_name": users[payer_id]["display_name"] if payer_id in users else "Joint",
                "total_amount": total,
                "currency": r["currency"] or "INR",
                "note": r["note"] or "",
                "is_settled": is_settled,
                "carried_over": carried_over,
                "participants": parts,
                "impact_text": impact_text,
                "impact_amount": impact_amount,
                "impact_from_user_id": impact_from_uid,
                "impact_to_user_id": impact_to_uid,
                "can_edit": r["acct_owner_type"] == "joint" or r["owner_user_id"] == user_id or r["created_by_user_id"] == user_id,
            }
        )

    balances = []
    for uid in sorted(users.keys()):
        net = round(paid_totals[uid] - owed_totals[uid], 2)
        balances.append(
            {
                "user_id": uid,
                "display_name": users[uid]["display_name"],
                "paid": paid_totals[uid],
                "owed": owed_totals[uid],
                "net": net,
            }
        )

    # Simple greedy settle-up lines (works cleanly for 2 or more household members)
    debtors = [[b["user_id"], b["display_name"], -b["net"]] for b in balances if b["net"] < -0.01]
    creditors = [[b["user_id"], b["display_name"], b["net"]] for b in balances if b["net"] > 0.01]
    debtors.sort(key=lambda x: -x[2])
    creditors.sort(key=lambda x: -x[2])
    settle_lines: list[dict[str, Any]] = []
    di, ci = 0, 0
    while di < len(debtors) and ci < len(creditors):
        pay = round(min(debtors[di][2], creditors[ci][2]), 2)
        if pay > 0.01:
            settle_lines.append(
                {
                    "from_user_id": debtors[di][0],
                    "from_name": debtors[di][1],
                    "to_user_id": creditors[ci][0],
                    "to_name": creditors[ci][1],
                    "amount": pay,
                    "summary": f"{debtors[di][1]} owes {creditors[ci][1]}",
                }
            )
        debtors[di][2] = round(debtors[di][2] - pay, 2)
        creditors[ci][2] = round(creditors[ci][2] - pay, 2)
        if debtors[di][2] <= 0.01:
            di += 1
        if creditors[ci][2] <= 0.01:
            ci += 1

    my_bal = next((b["net"] for b in balances if b["user_id"] == user_id), 0.0)
    return {
        "month": ym,
        "stats": {
            "split_count": len(items),
            "unsettled_count": unsettled_count,
            "carried_over_count": carried_over_count,
            "total_volume": total_volume,
            "my_net": my_bal,
        },
        "balances": balances,
        "settle_lines": settle_lines,
        "splits": items,
    }


def set_split_settled(db: Database, txn_id: int, actor_user_id: int, is_settled: bool) -> dict[str, Any]:
    with db.read() as conn:
        row = conn.execute(
            """
            SELECT s.id, s.created_by_user_id, s.paid_by_user_id, t.owner_user_id, a.owner_type AS acct_owner_type
            FROM splits s
            JOIN transactions t ON t.id = s.transaction_id
            JOIN accounts a ON a.id = t.account_id
            WHERE s.transaction_id = ?
            """,
            (txn_id,),
        ).fetchone()
    if not row:
        raise LookupError("Split not found")
    with db.read() as conn:
        is_participant = bool(
            conn.execute(
                "SELECT 1 FROM split_participants WHERE split_id = ? AND user_id = ?",
                (int(row["id"]), actor_user_id),
            ).fetchone()
        )
    if (
        row["acct_owner_type"] == "personal"
        and row["owner_user_id"] != actor_user_id
        and row["created_by_user_id"] != actor_user_id
        and not is_participant
    ):
        raise LookupError("Split not found")
    now = utc_now()
    with db.write() as conn:
        conn.execute(
            "UPDATE splits SET is_settled = ?, settled_at = ?, updated_at = ? WHERE id = ?",
            (1 if is_settled else 0, now if is_settled else None, now, int(row["id"])),
        )
    return {"transaction_id": txn_id, "is_settled": is_settled}
