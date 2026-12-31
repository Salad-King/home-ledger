from __future__ import annotations

import hashlib
import json
import random
from datetime import date
from typing import Any

from .db import Database, utc_now
from .parser import ParseResult, apply_single_learned_rule

DEFAULT_FULL_JUDGE_DAYS = 30
DEFAULT_DAILY_SAMPLE_LIMIT = 10
DEFAULT_RANDOM_SEED = "home-ledger-judge-v1"


def ensure_judge_started(db: Database, today_str: str | None = None) -> str:
    started = db.get_setting("judge_started_at", "").strip()
    if not started:
        started = today_str or date.today().isoformat()
        db.set_setting("judge_started_at", started)
    return started


def get_judge_status(db: Database, today_str: str | None = None) -> dict[str, Any]:
    today = today_str or date.today().isoformat()
    started_str = ensure_judge_started(db, today)
    try:
        day_index = max(0, (date.fromisoformat(today) - date.fromisoformat(started_str)).days)
    except ValueError:
        day_index = 0
        started_str = today

    enabled = db.get_setting("judge_enabled", "1").strip() not in ("0", "false", "no")
    try:
        daily_limit = max(0, int(db.get_setting("judge_daily_sample_limit", str(DEFAULT_DAILY_SAMPLE_LIMIT)) or DEFAULT_DAILY_SAMPLE_LIMIT))
    except ValueError:
        daily_limit = DEFAULT_DAILY_SAMPLE_LIMIT
    try:
        full_days = max(0, int(db.get_setting("judge_full_days", str(DEFAULT_FULL_JUDGE_DAYS)) or DEFAULT_FULL_JUDGE_DAYS))
    except ValueError:
        full_days = DEFAULT_FULL_JUDGE_DAYS
    seed = db.get_setting("judge_random_seed", DEFAULT_RANDOM_SEED).strip() or DEFAULT_RANDOM_SEED

    in_month_1 = day_index < full_days
    with db.read() as conn:
        judged_today = conn.execute(
            "SELECT COUNT(*) AS cnt FROM email_logs WHERE judge_date = ? AND judge_verdict IN ('pass', 'fail')",
            (today,),
        ).fetchone()["cnt"]
        totals = conn.execute(
            """
            SELECT
                COALESCE(SUM(CASE WHEN judge_verdict = 'pass' THEN 1 ELSE 0 END), 0) AS pass_count,
                COALESCE(SUM(CASE WHEN judge_verdict = 'fail' THEN 1 ELSE 0 END), 0) AS fail_count,
                COALESCE(SUM(judge_tokens), 0) AS judge_tokens
            FROM email_logs
            """
        ).fetchone()
        rule_count = conn.execute("SELECT COUNT(*) AS cnt FROM regex_rules WHERE enabled = 1").fetchone()["cnt"]
        tpl_row = conn.execute(
            "SELECT COUNT(*) AS total, COALESCE(SUM(CASE WHEN status = 'finalized' THEN 1 ELSE 0 END), 0) AS finalized FROM email_templates"
        ).fetchone()

    pass_cnt = int(totals["pass_count"])
    fail_cnt = int(totals["fail_count"])
    total_judged = pass_cnt + fail_cnt
    accuracy = round((pass_cnt / total_judged) * 100.0, 1) if total_judged > 0 else None

    return {
        "enabled": enabled,
        "started_at": started_str,
        "day_number": day_index + 1,
        "full_judge_days": full_days,
        "phase": "month1_all" if in_month_1 else "daily_sample",
        "days_remaining_full": max(0, full_days - day_index),
        "daily_sample_limit": daily_limit,
        "random_seed": seed,
        "judged_today": int(judged_today),
        "pass_count": pass_cnt,
        "fail_count": fail_cnt,
        "accuracy_pct": accuracy,
        "judge_tokens": int(totals["judge_tokens"]),
        "active_rules_count": int(rule_count),
        "template_count": int(tpl_row["total"] or 0),
        "finalized_templates_count": int(tpl_row["finalized"] or 0),
    }


def should_run_judge(
    db: Database,
    email_key: str,
    today_str: str | None = None,
) -> tuple[bool, str]:
    """Decide whether to invoke LLM-as-a-Judge for a regex-parsed email.

    Policy:
    - Month 1 (days 0..29 from judge_started_at, configurable via judge_full_days): judge 100% of requests.
    - After Month 1 (day 30+): stop full judging; randomly sample up to
      `judge_daily_sample_limit` (default 10) requests per day using a
      deterministic daily seed derived from `judge_random_seed`.
    """
    st = get_judge_status(db, today_str)
    if not st["enabled"]:
        return False, "judge_disabled"
    if st["phase"] == "month1_all":
        return True, f"month1_day_{st['day_number']}"
    if st["daily_sample_limit"] <= 0:
        return False, "sampling_limit_zero"
    if st["judged_today"] >= st["daily_sample_limit"]:
        return False, "daily_cap_reached"

    today = today_str or date.today().isoformat()
    # Deterministic seeded random draw per email & day (reproducible sampling)
    digest = hashlib.sha256(f"{st['random_seed']}:{today}:{email_key}".encode("utf-8")).hexdigest()
    rng = random.Random(int(digest[:16], 16))
    # Estimate recent daily email volume; if volume <= limit, sample every email up to cap;
    # otherwise sample proportionally so ~limit requests are spread randomly across the day.
    with db.read() as conn:
        seen_today = conn.execute(
            "SELECT COUNT(*) AS cnt FROM email_logs WHERE created_at LIKE ? AND parse_method IN ('regex', 'learned_regex')",
            (f"{today}%",),
        ).fetchone()["cnt"]
    limit = st["daily_sample_limit"]
    remaining_slots = max(0, limit - st["judged_today"])
    if seen_today < limit:
        return True, f"daily_sample_{st['judged_today'] + 1}_of_{limit}"
    # Deterministic probabilistic sampling as volume grows past daily cap
    prob = remaining_slots / max(remaining_slots + 1, seen_today)
    if rng.random() < max(0.1, min(1.0, prob * 2.0)):
        return True, f"daily_sample_{st['judged_today'] + 1}_of_{limit}"
    return False, "not_sampled_today"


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
            "fixed_fields_json, sample_subject, enabled, hits, judge_pass, judge_fail, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 1, 0, 1, 0, ?, ?)",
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


def record_rule_outcome(db: Database, rule_id: int | None, verdict: str = "") -> None:
    if not rule_id:
        return
    now = utc_now()
    with db.write() as conn:
        conn.execute("UPDATE regex_rules SET hits = hits + 1, updated_at = ? WHERE id = ?", (now, rule_id))
        if verdict == "pass":
            conn.execute("UPDATE regex_rules SET judge_pass = judge_pass + 1 WHERE id = ?", (rule_id,))
        elif verdict == "fail":
            conn.execute("UPDATE regex_rules SET judge_fail = judge_fail + 1 WHERE id = ?", (rule_id,))
            # Auto-disable a learned rule if the judge repeatedly catches failures
            row = conn.execute(
                "SELECT judge_pass, judge_fail FROM regex_rules WHERE id = ?", (rule_id,)
            ).fetchone()
            if row and int(row["judge_fail"]) >= 2 and int(row["judge_fail"]) > int(row["judge_pass"]):
                conn.execute("UPDATE regex_rules SET enabled = 0 WHERE id = ?", (rule_id,))


def load_enabled_rules(db: Database) -> list[dict[str, Any]]:
    with db.read() as conn:
        rows = conn.execute(
            "SELECT * FROM regex_rules WHERE enabled = 1 ORDER BY hits DESC, judge_pass DESC, id DESC"
        ).fetchall()
    return [dict(r) for r in rows]
