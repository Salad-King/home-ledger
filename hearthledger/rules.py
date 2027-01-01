from __future__ import annotations

import json
from typing import Any

from .db import Database, utc_now
from .parser import ParseResult, apply_single_learned_rule


def verify_and_save_learned_rule(
    db: Database,
    candidate: dict[str, Any],
    sender: str,
    subject: str,
    body: str,
    fallback_date: str | None,
    default_currency: str,
    expected: ParseResult,
) -> dict[str, Any] | None:
    """Verify an LLM-synthesized regex rule against the actual email before storing it."""
    if not isinstance(candidate, dict) or expected.kind not in ("transaction", "bill"):
        return None
    rule_kind = str(candidate.get("kind") or expected.kind).lower()
    if rule_kind != expected.kind:
        return None
    match_pat = str(candidate.get("match_pattern") or "").strip()
    patterns = candidate.get("patterns")
    if not match_pat or not isinstance(patterns, dict):
        return None
    fixed = candidate.get("fixed_fields") if isinstance(candidate.get("fixed_fields"), dict) else {}

    temp_rule = {
        "id": None,
        "name": str(candidate.get("name") or f"Learned {expected.kind}").strip()[:80],
        "kind": rule_kind,
        "sender_pattern": str(candidate.get("sender_pattern") or "").strip()[:200],
        "match_pattern": match_pat[:300],
        "patterns_json": patterns,
        "fixed_fields_json": fixed,
        "enabled": 1,
    }

    verified = apply_single_learned_rule(
        temp_rule, sender, subject, body, fallback_date=fallback_date, default_currency=default_currency
    )
    if not verified or verified.kind != expected.kind:
        return None

    # Ensure key numeric/date fields match the verified LLM extraction
    if expected.kind == "transaction" and expected.transaction and verified.transaction:
        if abs(verified.transaction.amount - expected.transaction.amount) > 0.01:
            return None
    elif expected.kind == "bill" and expected.bill and verified.bill:
        if abs(verified.bill.total_amount_due - expected.bill.total_amount_due) > 0.01:
            return None
        if verified.bill.due_date != expected.bill.due_date:
            return None

    now = utc_now()
    pat_str = json.dumps(patterns, sort_keys=True)
    fix_str = json.dumps(fixed, sort_keys=True)
    with db.write() as conn:
        dup = conn.execute(
            "SELECT id FROM regex_rules WHERE match_pattern = ? AND patterns_json = ?",
            (temp_rule["match_pattern"], pat_str),
        ).fetchone()
        if dup:
            return {"id": int(dup["id"]), "name": temp_rule["name"], "status": "existing"}
        cur = conn.execute(
            "INSERT INTO regex_rules(name, kind, sender_pattern, match_pattern, patterns_json, "
            "fixed_fields_json, sample_subject, enabled, hits, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 1, 0, ?, ?)",
            (
                temp_rule["name"],
                rule_kind,
                temp_rule["sender_pattern"],
                temp_rule["match_pattern"],
                pat_str,
                fix_str,
                (subject or "")[:160],
                now,
                now,
            ),
        )
        return {"id": int(cur.lastrowid), "name": temp_rule["name"], "status": "created"}


def record_rule_hit(db: Database, rule_id: int | None) -> None:
    if not rule_id:
        return
    now = utc_now()
    with db.write() as conn:
        conn.execute("UPDATE regex_rules SET hits = hits + 1, updated_at = ? WHERE id = ?", (now, rule_id))


def load_enabled_rules(db: Database) -> list[dict[str, Any]]:
    with db.read() as conn:
        rows = conn.execute(
            "SELECT * FROM regex_rules WHERE enabled = 1 ORDER BY hits DESC, id DESC"
        ).fetchall()
    return [dict(r) for r in rows]
