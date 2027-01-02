from __future__ import annotations

import json
import logging
import math
import re
import sqlite3
from datetime import date, datetime, timedelta
from typing import Any

from .analytics import get_dashboard_summary
from .bookkeeping import get_budgets_with_spend
from .db import Database, utc_now
from .timeline import get_local_tz, parse_iso_timestamp

logger = logging.getLogger(__name__)

CHALLENGE_REWARD_XP = 75
BADGE_UNLOCK_XP = 35
CHECKIN_BASE_XP = 10
CHECKIN_STREAK_BONUS_CAP = 25

VALID_CHALLENGE_METRICS = ("home_spend_cap", "shared_bills_paid", "shared_txn_target")
VALID_MOTION_MODES = ("full", "reduced")
_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")

LEVEL_TITLES: list[tuple[int, str]] = [
    (1, "Ledger Rookie"),
    (2, "Pulse Starter"),
    (3, "Smart Saver"),
    (4, "Momentum Builder"),
    (5, "Budget Tactician"),
    (7, "Portfolio Pilot"),
    (10, "Wealth Architect"),
    (15, "Household CFO"),
]

BADGE_DEFS: list[dict[str, str]] = [
    {"key": "first_checkin", "title": "First Pulse", "description": "Claim your first daily pulse check-in.", "tier": "bronze"},
    {"key": "streak_7", "title": "7-Day Streak", "description": "Keep a 7-day check-in streak alive.", "tier": "silver"},
    {"key": "streak_30", "title": "30-Day Streak", "description": "Keep a 30-day check-in streak alive.", "tier": "gold"},
    {"key": "first_bill_paid", "title": "Bill Breaker", "description": "Mark your first bill fully paid.", "tier": "bronze"},
    {"key": "bill_streak_5", "title": "On-Time Pro", "description": "Pay 5 bills in a row on or before due date.", "tier": "gold"},
    {"key": "zero_inbox", "title": "Zero Inbox", "description": "Clear Needs Review all the way to zero.", "tier": "silver"},
    {"key": "split_settler", "title": "Split Settler", "description": "Settle your first shared split.", "tier": "bronze"},
    {"key": "budget_keeper", "title": "Budget Keeper", "description": "Close a month with every active budget under 100%.", "tier": "gold"},
    {"key": "savings_20", "title": "Saver 20%", "description": "Reach a 20% or higher monthly savings rate.", "tier": "silver"},
    {"key": "savings_35", "title": "Super Saver 35%", "description": "Reach a 35% or higher monthly savings rate.", "tier": "gold"},
    {"key": "portfolio_starter", "title": "Portfolio Starter", "description": "Track at least 1 investment holding.", "tier": "bronze"},
    {"key": "fd_builder", "title": "Deposit Builder", "description": "Track at least 1 active FD or RD.", "tier": "bronze"},
    {"key": "level_5", "title": "Budget Tactician", "description": "Reach Level 5.", "tier": "silver"},
    {"key": "level_10", "title": "Wealth Architect", "description": "Reach Level 10.", "tier": "gold"},
]

_BADGE_MAP: dict[str, dict[str, str]] = {b["key"]: b for b in BADGE_DEFS}


def local_today() -> date:
    """Single timezone-aware local calendar clock honoring TZ (e.g., Asia/Kolkata)."""
    return datetime.now(get_local_tz()).date()


def _utc_to_local_month(raw: str | None) -> str:
    parsed = parse_iso_timestamp(raw)
    if parsed is not None:
        _, epoch = parsed
        return datetime.fromtimestamp(epoch, tz=get_local_tz()).strftime("%Y-%m")
    return str(raw or "").strip()[:7]


def _month_str(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def _prev_month_str(ym: str) -> str:
    y, m = int(ym[:4]), int(ym[5:7])
    if m == 1:
        return f"{y - 1:04d}-12"
    return f"{y:04d}-{m - 1:02d}"


def _week_key(d: date) -> str:
    iso = d.isocalendar()
    return f"{iso[0]:04d}-W{iso[1]:02d}"


def _validate_month(ym: str | None, fallback: str) -> str:
    raw = (ym or "").strip()
    if not raw:
        return fallback
    if not _MONTH_RE.match(raw):
        raise ValueError("Month must be in YYYY-MM format")
    return raw


def compute_level(total_xp: int) -> dict[str, Any]:
    xp = max(0, int(total_xp or 0))
    level = int(math.floor(math.sqrt(xp / 100.0))) + 1
    level_floor_xp = ((level - 1) ** 2) * 100
    next_level_xp = (level ** 2) * 100
    span = max(1, next_level_xp - level_floor_xp)
    progress_pct = round(min(100.0, max(0.0, ((xp - level_floor_xp) / span) * 100.0)), 1)
    title = LEVEL_TITLES[0][1]
    for min_level, label in LEVEL_TITLES:
        if level >= min_level:
            title = label
    return {
        "level": level,
        "title": title,
        "total_xp": xp,
        "level_floor_xp": level_floor_xp,
        "next_level_xp": next_level_xp,
        "progress_pct": progress_pct,
    }


def _empty_delta() -> dict[str, Any]:
    return {
        "xp_gained": 0,
        "events": [],
        "new_badges": [],
        "level_up": None,
        "quests_completed": [],
    }


def _ensure_state_conn(conn: sqlite3.Connection, user_id: int) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM gamification_state WHERE user_id = ?", (int(user_id),)).fetchone()
    if row is None:
        now = utc_now()
        conn.execute(
            "INSERT OR IGNORE INTO gamification_state(user_id, updated_at) VALUES (?, ?)",
            (int(user_id), now),
        )
        row = conn.execute("SELECT * FROM gamification_state WHERE user_id = ?", (int(user_id),)).fetchone()
    return dict(row)


def ensure_state(db: Database, user_id: int) -> dict[str, Any]:
    with db.write() as conn:
        return _ensure_state_conn(conn, user_id)


def update_preferences(
    db: Database,
    user_id: int,
    *,
    motion_mode: str | None = None,
    sound_enabled: bool | None = None,
) -> dict[str, Any]:
    sets: list[str] = []
    params: list[Any] = []
    if motion_mode is not None:
        mm = str(motion_mode).strip().lower()
        if mm not in VALID_MOTION_MODES:
            raise ValueError("motion_mode must be 'full' or 'reduced'")
        sets.append("motion_mode = ?")
        params.append(mm)
    if sound_enabled is not None:
        if isinstance(sound_enabled, bool):
            parsed_sound = sound_enabled
        elif isinstance(sound_enabled, str):
            low = sound_enabled.strip().lower()
            if low in ("true", "1"):
                parsed_sound = True
            elif low in ("false", "0"):
                parsed_sound = False
            else:
                raise ValueError("sound_enabled must be a boolean")
        else:
            raise ValueError("sound_enabled must be a boolean")
        sets.append("sound_enabled = ?")
        params.append(1 if parsed_sound else 0)
    with db.write() as conn:
        _ensure_state_conn(conn, user_id)
        if sets:
            sets.append("updated_at = ?")
            params.append(utc_now())
            params.append(int(user_id))
            conn.execute(f"UPDATE gamification_state SET {', '.join(sets)} WHERE user_id = ?", params)
        row = conn.execute("SELECT * FROM gamification_state WHERE user_id = ?", (int(user_id),)).fetchone()
    return {
        "motion_mode": row["motion_mode"],
        "sound_enabled": bool(row["sound_enabled"]),
    }


def _award_event(
    conn: sqlite3.Connection,
    user_id: int,
    event_type: str,
    xp: int,
    label: str,
    dedup_key: str,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    now = utc_now()
    meta_json = json.dumps(meta or {}, separators=(",", ":"))
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO gamification_events(user_id, event_type, xp, label, dedup_key, meta_json, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (int(user_id), event_type, int(xp), label, dedup_key, meta_json, now),
    )
    if cur.rowcount != 1:
        return None
    conn.execute(
        "UPDATE gamification_state SET total_xp = total_xp + ?, updated_at = ? WHERE user_id = ?",
        (int(xp), now, int(user_id)),
    )
    return {
        "event_type": event_type,
        "xp": int(xp),
        "label": label,
        "dedup_key": dedup_key,
        "meta": meta or {},
        "created_at": now,
    }


def _unlock_badge(
    conn: sqlite3.Connection,
    user_id: int,
    badge_key: str,
    *,
    award_xp: bool = True,
    events: list[dict[str, Any]] | None = None,
    new_badges: list[dict[str, Any]] | None = None,
) -> bool:
    meta = _BADGE_MAP.get(badge_key)
    if not meta:
        return False
    now = utc_now()
    cur = conn.execute(
        "INSERT OR IGNORE INTO gamification_badges(user_id, badge_key, unlocked_at) VALUES (?, ?, ?)",
        (int(user_id), badge_key, now),
    )
    if cur.rowcount != 1:
        return False
    if award_xp:
        ev = _award_event(
            conn,
            user_id,
            "badge_unlock",
            BADGE_UNLOCK_XP,
            f"Badge unlocked: {meta['title']}",
            f"badge:{user_id}:{badge_key}",
            {"badge_key": badge_key},
        )
        if ev and events is not None:
            events.append(ev)
    if new_badges is not None:
        new_badges.append({**meta, "unlocked": True, "unlocked_at": now})
    return True


def _check_level_badges(
    conn: sqlite3.Connection,
    user_id: int,
    *,
    events: list[dict[str, Any]] | None = None,
    new_badges: list[dict[str, Any]] | None = None,
) -> None:
    # Run twice so level_5 XP boost can cascade if it crosses level_10 (safe & bounded)
    for _ in range(2):
        row = conn.execute("SELECT total_xp FROM gamification_state WHERE user_id = ?", (int(user_id),)).fetchone()
        if not row:
            return
        lvl = compute_level(int(row["total_xp"]))["level"]
        unlocked_any = False
        if lvl >= 5:
            unlocked_any = _unlock_badge(conn, user_id, "level_5", award_xp=True, events=events, new_badges=new_badges) or unlocked_any
        if lvl >= 10:
            unlocked_any = _unlock_badge(conn, user_id, "level_10", award_xp=True, events=events, new_badges=new_badges) or unlocked_any
        if not unlocked_any:
            return


def _finalize_delta(
    conn: sqlite3.Connection,
    user_id: int,
    before_level: dict[str, Any],
    events: list[dict[str, Any]],
    new_badges: list[dict[str, Any]],
    quests_completed: list[dict[str, Any]],
) -> dict[str, Any]:
    row = conn.execute("SELECT total_xp FROM gamification_state WHERE user_id = ?", (int(user_id),)).fetchone()
    after_level = compute_level(int(row["total_xp"])) if row else before_level
    level_up = None
    if after_level["level"] > before_level["level"]:
        level_up = {
            "from_level": before_level["level"],
            "to_level": after_level["level"],
            "title": after_level["title"],
        }
    return {
        "xp_gained": sum(int(e["xp"]) for e in events),
        "events": events,
        "new_badges": new_badges,
        "level_up": level_up,
        "quests_completed": quests_completed,
    }


def _count_visible_needs_review(conn: sqlite3.Connection, user_id: int) -> int:
    row = conn.execute(
        """
        SELECT COUNT(*) AS cnt
        FROM transactions t
        JOIN accounts a ON a.id = t.account_id
        JOIN email_logs e ON e.id = t.raw_email_id
        WHERE (a.owner_type = 'joint' OR t.is_shared = 1 OR t.owner_user_id = ?)
          AND COALESCE(e.needs_review, 0) = 1
        """,
        (int(user_id),),
    ).fetchone()
    return int(row["cnt"] if row else 0)


def _has_event(conn: sqlite3.Connection, dedup_key: str) -> bool:
    row = conn.execute("SELECT 1 FROM gamification_events WHERE dedup_key = ?", (dedup_key,)).fetchone()
    return row is not None


def claim_daily_checkin(db: Database, user_id: int, today: date | None = None) -> dict[str, Any]:
    d = today or local_today()
    d_iso = d.isoformat()
    yesterday_iso = (d - timedelta(days=1)).isoformat()
    already_checked_in = False
    delta = _empty_delta()

    with db.write() as conn:
        state = _ensure_state_conn(conn, user_id)
        before_level = compute_level(int(state["total_xp"]))
        if state.get("last_checkin_date") == d_iso:
            already_checked_in = True
        else:
            events: list[dict[str, Any]] = []
            new_badges: list[dict[str, Any]] = []
            quests_completed: list[dict[str, Any]] = []

            prev_streak = int(state.get("checkin_streak") or 0)
            if state.get("last_checkin_date") == yesterday_iso:
                new_streak = prev_streak + 1
            else:
                new_streak = 1
            longest = max(int(state.get("longest_checkin_streak") or 0), new_streak)

            streak_bonus = 0
            if new_streak > 0 and new_streak % 7 == 0:
                streak_bonus = min(CHECKIN_STREAK_BONUS_CAP, (new_streak // 7) * 5)
            xp = CHECKIN_BASE_XP + streak_bonus

            now = utc_now()
            conn.execute(
                """
                UPDATE gamification_state
                SET checkin_streak = ?, longest_checkin_streak = ?, last_checkin_date = ?, updated_at = ?
                WHERE user_id = ?
                """,
                (new_streak, longest, d_iso, now, int(user_id)),
            )
            label = f"Daily pulse ({new_streak}-day streak)" if streak_bonus else "Daily pulse"
            ev = _award_event(
                conn,
                user_id,
                "checkin",
                xp,
                label,
                f"checkin:{user_id}:{d_iso}",
                {"streak": new_streak, "streak_bonus": streak_bonus},
            )
            if ev:
                events.append(ev)

            _unlock_badge(conn, user_id, "first_checkin", award_xp=True, events=events, new_badges=new_badges)
            if new_streak >= 7:
                _unlock_badge(conn, user_id, "streak_7", award_xp=True, events=events, new_badges=new_badges)
            if new_streak >= 30:
                _unlock_badge(conn, user_id, "streak_30", award_xp=True, events=events, new_badges=new_badges)
            _check_level_badges(conn, user_id, events=events, new_badges=new_badges)
            delta = _finalize_delta(conn, user_id, before_level, events, new_badges, quests_completed)

    snapshot = get_gamification_snapshot(db, user_id, today=d)
    return {
        "already_checked_in": already_checked_in,
        "delta": delta,
        "gamification": snapshot,
    }


def record_action(
    db: Database,
    user_id: int,
    action: str,
    *,
    entity_id: int | None = None,
    bill_due_date: str = "",
    paid_date: str = "",
    prev_review_count: int | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    d = today or local_today()
    d_iso = d.isoformat()
    yesterday_iso = (d - timedelta(days=1)).isoformat()
    wk = _week_key(d)
    act = (action or "").strip().lower()

    with db.write() as conn:
        state = _ensure_state_conn(conn, user_id)
        before_level = compute_level(int(state["total_xp"]))
        events: list[dict[str, Any]] = []
        new_badges: list[dict[str, Any]] = []
        quests_completed: list[dict[str, Any]] = []
        now = utc_now()

        if act == "bill_paid":
            if entity_id is None:
                return _empty_delta()
            bill_row = conn.execute("SELECT status, due_date FROM bills WHERE id = ?", (int(entity_id),)).fetchone()
            if bill_row is None or bill_row["status"] != "paid":
                return _empty_delta()
            effective_due = (bill_due_date or (bill_row["due_date"] if bill_row else "") or "").strip()[:10]
            effective_paid = (paid_date or d_iso).strip()[:10]

            ev = _award_event(
                conn,
                user_id,
                "bill_paid",
                25,
                "Bill marked paid",
                f"bill_paid:{user_id}:{int(entity_id)}",
                {"bill_id": int(entity_id)},
            )
            if ev:
                events.append(ev)
                if effective_due and effective_paid and effective_paid <= effective_due:
                    ev_ot = _award_event(
                        conn,
                        user_id,
                        "bill_ontime",
                        15,
                        "Paid on time",
                        f"bill_ontime:{user_id}:{int(entity_id)}",
                        {"bill_id": int(entity_id), "due_date": effective_due, "paid_date": effective_paid},
                    )
                    if ev_ot:
                        events.append(ev_ot)
                    new_bill_streak = int(state.get("ontime_bill_streak") or 0) + 1
                    longest_bill = max(int(state.get("longest_bill_streak") or 0), new_bill_streak)
                    conn.execute(
                        "UPDATE gamification_state SET ontime_bill_streak = ?, longest_bill_streak = ?, updated_at = ? WHERE user_id = ?",
                        (new_bill_streak, longest_bill, now, int(user_id)),
                    )
                    if new_bill_streak >= 5:
                        _unlock_badge(conn, user_id, "bill_streak_5", award_xp=True, events=events, new_badges=new_badges)
                elif effective_due and effective_paid and effective_paid > effective_due:
                    conn.execute(
                        "UPDATE gamification_state SET ontime_bill_streak = 0, updated_at = ? WHERE user_id = ?",
                        (now, int(user_id)),
                    )

                _unlock_badge(conn, user_id, "first_bill_paid", award_xp=True, events=events, new_badges=new_badges)
                q_ev = _award_event(
                    conn,
                    user_id,
                    "quest_complete",
                    35,
                    "Quest complete: Bill Crusher",
                    f"quest:{user_id}:bill_crusher:{wk}",
                    {"quest_key": "bill_crusher", "period_key": wk},
                )
                if q_ev:
                    events.append(q_ev)
                    quests_completed.append({"key": "bill_crusher", "title": "Bill Crusher", "xp": 35})

        elif act == "split_settled":
            if entity_id is None:
                return _empty_delta()
            split_row = conn.execute("SELECT is_settled FROM splits WHERE id = ?", (int(entity_id),)).fetchone()
            if split_row is None or int(split_row["is_settled"] or 0) != 1:
                return _empty_delta()
            ev = _award_event(
                conn,
                user_id,
                "split_settled",
                20,
                "Split settled",
                f"split_settled:{user_id}:{int(entity_id)}",
                {"split_id": int(entity_id)},
            )
            if ev:
                events.append(ev)
                _unlock_badge(conn, user_id, "split_settler", award_xp=True, events=events, new_badges=new_badges)
                q_ev = _award_event(
                    conn,
                    user_id,
                    "quest_complete",
                    30,
                    "Quest complete: Split Settler",
                    f"quest:{user_id}:split_settler:{wk}",
                    {"quest_key": "split_settler", "period_key": wk},
                )
                if q_ev:
                    events.append(q_ev)
                    quests_completed.append({"key": "split_settler", "title": "Split Settler", "xp": 30})

        elif act == "review_item":
            dedup_entity = int(entity_id) if entity_id is not None else d_iso
            ev = _award_event(
                conn,
                user_id,
                "review_item",
                10,
                "Needs Review resolved",
                f"review_item:{user_id}:{dedup_entity}",
                {"entity_id": dedup_entity},
            )
            if ev:
                events.append(ev)
            if prev_review_count is not None and int(prev_review_count) > 0:
                remaining = _count_visible_needs_review(conn, user_id)
                if remaining == 0:
                    rz_ev = _award_event(
                        conn,
                        user_id,
                        "review_zero",
                        30,
                        "Zero Inbox achieved",
                        f"review_zero:{user_id}:{d_iso}",
                        {"date": d_iso},
                    )
                    if rz_ev:
                        events.append(rz_ev)
                        last_rz = state.get("last_review_zero_date") or ""
                        if last_rz == yesterday_iso:
                            new_rz_streak = int(state.get("review_zero_streak") or 0) + 1
                        elif last_rz == d_iso:
                            new_rz_streak = max(1, int(state.get("review_zero_streak") or 0))
                        else:
                            new_rz_streak = 1
                        conn.execute(
                            "UPDATE gamification_state SET review_zero_streak = ?, last_review_zero_date = ?, updated_at = ? WHERE user_id = ?",
                            (new_rz_streak, d_iso, now, int(user_id)),
                        )
                    _unlock_badge(conn, user_id, "zero_inbox", award_xp=True, events=events, new_badges=new_badges)
                    q_ev = _award_event(
                        conn,
                        user_id,
                        "quest_complete",
                        25,
                        "Quest complete: Clear Needs Review",
                        f"quest:{user_id}:clear_review:{d_iso}",
                        {"quest_key": "clear_review", "period_key": d_iso},
                    )
                    if q_ev:
                        events.append(q_ev)
                        quests_completed.append({"key": "clear_review", "title": "Clear Needs Review", "xp": 25})

        elif act == "snapshot":
            acct_key = int(entity_id) if entity_id is not None else 0
            ev = _award_event(
                conn,
                user_id,
                "snapshot",
                15,
                "Balance snapshot logged",
                f"snapshot:{user_id}:{acct_key}:{d_iso}",
                {"account_id": acct_key},
            )
            if ev:
                events.append(ev)
            q_ev = _award_event(
                conn,
                user_id,
                "quest_complete",
                25,
                "Quest complete: Balance Check",
                f"quest:{user_id}:balance_check:{wk}",
                {"quest_key": "balance_check", "period_key": wk},
            )
            if q_ev:
                events.append(q_ev)
                quests_completed.append({"key": "balance_check", "title": "Balance Check", "xp": 25})

        elif act == "market_sync":
            ev = _award_event(
                conn,
                user_id,
                "market_sync",
                5,
                "Market & FX sync",
                f"market_sync:{user_id}:{d_iso}",
                {"date": d_iso},
            )
            if ev:
                events.append(ev)
            q_ev = _award_event(
                conn,
                user_id,
                "quest_complete",
                25,
                "Quest complete: Balance Check",
                f"quest:{user_id}:balance_check:{wk}",
                {"quest_key": "balance_check", "period_key": wk},
            )
            if q_ev:
                events.append(q_ev)
                quests_completed.append({"key": "balance_check", "title": "Balance Check", "xp": 25})
        else:
            raise ValueError(f"Unsupported gamification action: {action}")

        _check_level_badges(conn, user_id, events=events, new_badges=new_badges)
        return _finalize_delta(conn, user_id, before_level, events, new_badges, quests_completed)


def safe_record_gamification(
    db: Database,
    user_id: int | None,
    action: str,
    **kwargs: Any,
) -> dict[str, Any] | None:
    if user_id is None:
        return None
    try:
        return record_action(db, int(user_id), action, **kwargs)
    except Exception as exc:
        logger.warning("gamification_hook_failed action=%s user_id=%s err=%s", action, user_id, exc)
        return None


def upsert_home_challenge(db: Database, user_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    raw_month = str(payload.get("month") or "").strip()
    if not _MONTH_RE.match(raw_month):
        raise ValueError("Challenge month must be in YYYY-MM format")
    title = str(payload.get("title") or "").strip()[:80]
    if not title:
        raise ValueError("Challenge title is required")
    metric = str(payload.get("metric") or "home_spend_cap").strip().lower()
    if metric not in VALID_CHALLENGE_METRICS:
        raise ValueError(f"metric must be one of {', '.join(VALID_CHALLENGE_METRICS)}")
    try:
        target_value = float(payload.get("target_value"))
    except (TypeError, ValueError) as exc:
        raise ValueError("target_value must be a positive number") from exc
    if not math.isfinite(target_value) or target_value <= 0:
        raise ValueError("target_value must be a finite number greater than zero")

    now = utc_now()
    challenge_id = payload.get("id")
    with db.write() as conn:
        if challenge_id is not None and str(challenge_id).strip() != "":
            if isinstance(challenge_id, bool):
                raise ValueError("Invalid challenge id")
            cid = int(challenge_id)
            existing = conn.execute("SELECT * FROM home_challenges WHERE id = ?", (cid,)).fetchone()
            if not existing:
                raise LookupError("Challenge not found")
            reset_completion = (
                str(existing["month"]) != raw_month
                or str(existing["metric"]) != metric
                or float(existing["target_value"]) != float(target_value)
            )
            if reset_completion:
                conn.execute(
                    """
                    UPDATE home_challenges
                    SET month = ?, title = ?, metric = ?, target_value = ?, reward_xp = ?, is_completed = 0, completed_at = NULL, updated_at = ?
                    WHERE id = ?
                    """,
                    (raw_month, title, metric, target_value, CHALLENGE_REWARD_XP, now, cid),
                )
            else:
                conn.execute(
                    """
                    UPDATE home_challenges
                    SET month = ?, title = ?, metric = ?, target_value = ?, reward_xp = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (raw_month, title, metric, target_value, CHALLENGE_REWARD_XP, now, cid),
                )
            row = conn.execute("SELECT * FROM home_challenges WHERE id = ?", (cid,)).fetchone()
        else:
            cid = int(
                conn.execute(
                    """
                    INSERT INTO home_challenges(month, title, metric, target_value, reward_xp, created_by_user_id, is_completed, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)
                    """,
                    (raw_month, title, metric, target_value, CHALLENGE_REWARD_XP, int(user_id), now, now),
                ).lastrowid
            )
            row = conn.execute("SELECT * FROM home_challenges WHERE id = ?", (cid,)).fetchone()
    return dict(row)


def delete_home_challenge(db: Database, challenge_id: int) -> bool:
    with db.write() as conn:
        cur = conn.execute("DELETE FROM home_challenges WHERE id = ?", (int(challenge_id),))
        return cur.rowcount > 0


def _compute_challenge_current(db: Database, user_id: int, ym: str, metric: str, home_expenses_cache: dict[str, float]) -> float:
    if metric == "home_spend_cap":
        if ym not in home_expenses_cache:
            summary = get_dashboard_summary(db, user_id, ym)
            home_expenses_cache[ym] = float(summary["home"]["total_expenses"])
        return round(home_expenses_cache[ym], 2)
    with db.read() as conn:
        if metric == "shared_bills_paid":
            rows = conn.execute(
                """
                SELECT b.id, b.paid_at, b.due_date,
                       (SELECT MAX(bp.paid_date) FROM bill_payments bp WHERE bp.bill_id = b.id) AS last_paid_date
                FROM bills b
                WHERE b.is_shared = 1
                  AND b.status = 'paid'
                """
            ).fetchall()
            count = 0
            for r in rows:
                last_pd = str(r["last_paid_date"] or "").strip()
                if last_pd:
                    eff_ym = last_pd[:7]
                elif r["paid_at"]:
                    eff_ym = _utc_to_local_month(r["paid_at"])
                else:
                    eff_ym = str(r["due_date"] or "").strip()[:7]
                if eff_ym == ym:
                    count += 1
            return float(count)
        if metric == "shared_txn_target":
            row = conn.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM transactions t
                JOIN accounts a ON a.id = t.account_id
                WHERE (a.owner_type = 'joint' OR t.is_shared = 1)
                  AND t.txn_date LIKE ?
                """,
                (f"{ym}%",),
            ).fetchone()
            return float(row["cnt"] if row else 0)
    return 0.0


def get_gamification_snapshot(
    db: Database,
    user_id: int,
    month: str | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    d = today or local_today()
    d_iso = d.isoformat()
    real_month = _month_str(d)
    prev_month = _prev_month_str(real_month)
    display_month = _validate_month(month, real_month)
    wk = _week_key(d)

    # Read external analytics outside write lock
    home_expenses_cache: dict[str, float] = {}
    prev_summary = get_dashboard_summary(db, user_id, prev_month)
    real_summary = get_dashboard_summary(db, user_id, real_month)
    home_expenses_cache[prev_month] = float(prev_summary["home"]["total_expenses"])
    home_expenses_cache[real_month] = float(real_summary["home"]["total_expenses"])

    prev_budgets = get_budgets_with_spend(db, user_id, prev_month)["budgets"]
    real_budgets = get_budgets_with_spend(db, user_id, real_month)["budgets"]

    # Gather challenge months to evaluate (always include display_month and prev_month)
    eval_months = {display_month, prev_month}
    with db.read() as conn:
        raw_challenges = conn.execute(
            f"SELECT * FROM home_challenges WHERE month IN ({','.join('?' for _ in eval_months)}) ORDER BY month DESC, id ASC",
            tuple(sorted(eval_months)),
        ).fetchall()
    challenge_metrics: list[tuple[dict[str, Any], float]] = []
    for ch in raw_challenges:
        ch_d = dict(ch)
        current_val = _compute_challenge_current(db, user_id, ch_d["month"], ch_d["metric"], home_expenses_cache)
        challenge_metrics.append((ch_d, current_val))

    challenges_out: list[dict[str, Any]] = []
    with db.write() as conn:
        state = _ensure_state_conn(conn, user_id)
        now = utc_now()

        # Silent baseline badge seeding (no XP burst or celebratory popup on first load)
        has_holding = conn.execute(
            "SELECT 1 FROM portfolio_holdings WHERE user_id = ? LIMIT 1", (int(user_id),)
        ).fetchone()
        if has_holding:
            _unlock_badge(conn, user_id, "portfolio_starter", award_xp=False)

        has_deposit = conn.execute(
            "SELECT 1 FROM deposits WHERE user_id = ? LIMIT 1", (int(user_id),)
        ).fetchone()
        if has_deposit:
            _unlock_badge(conn, user_id, "fd_builder", award_xp=False)

        # Month-end Budget Guardian evaluation (strictly for closed prev_month)
        if state.get("last_budget_eval_month") != prev_month:
            # Only consider budgets that existed on or before prev_month
            eligible_budget_ids = {
                int(r["id"])
                for r in conn.execute(
                    "SELECT id, created_at FROM budgets WHERE scope = 'home' OR (scope = 'personal' AND owner_user_id = ?)",
                    (int(user_id),),
                ).fetchall()
                if _utc_to_local_month(r["created_at"]) <= prev_month
            }
            closed_budgets = [b for b in prev_budgets if int(b["id"]) in eligible_budget_ids]
            if closed_budgets:
                all_under = all(b["status"] != "over" for b in closed_budgets)
                if all_under:
                    new_ub = int(state.get("under_budget_streak") or 0) + 1
                    longest_ub = max(int(state.get("longest_under_budget_streak") or 0), new_ub)
                    conn.execute(
                        """
                        UPDATE gamification_state
                        SET under_budget_streak = ?, longest_under_budget_streak = ?, last_budget_eval_month = ?, updated_at = ?
                        WHERE user_id = ?
                        """,
                        (new_ub, longest_ub, prev_month, now, int(user_id)),
                    )
                    _award_event(
                        conn,
                        user_id,
                        "quest_complete",
                        50,
                        f"Quest complete: Budget Guardian ({prev_month})",
                        f"quest:{user_id}:budget_guardian:{prev_month}",
                        {"quest_key": "budget_guardian", "period_key": prev_month},
                    )
                    _unlock_badge(conn, user_id, "budget_keeper", award_xp=True)
                else:
                    conn.execute(
                        "UPDATE gamification_state SET under_budget_streak = 0, last_budget_eval_month = ?, updated_at = ? WHERE user_id = ?",
                        (prev_month, now, int(user_id)),
                    )

        # Savings-rate badges (only when income > 0)
        for summ in (prev_summary, real_summary):
            p = summ.get("personal") or {}
            if float(p.get("income") or 0) > 0:
                rate = float(p.get("savings_rate_pct") or 0)
                if rate >= 20.0:
                    _unlock_badge(conn, user_id, "savings_20", award_xp=True)
                if rate >= 35.0:
                    _unlock_badge(conn, user_id, "savings_35", award_xp=True)

        # Shared Home challenges evaluation & XP award (server-fixed reward_xp = 75)
        for ch_d, current_val in challenge_metrics:
            ym = ch_d["month"]
            metric = ch_d["metric"]
            target = float(ch_d["target_value"])
            completed_now = False
            if metric == "home_spend_cap":
                if ym < real_month:
                    if current_val <= target:
                        status = "completed"
                        completed_now = True
                    else:
                        status = "missed"
                else:
                    status = "on_track" if current_val <= target else "over"
            else:
                if current_val >= target:
                    status = "completed"
                    completed_now = True
                elif ym < real_month:
                    status = "missed"
                else:
                    status = "in_progress"

            is_comp = 1 if completed_now else int(ch_d.get("is_completed") or 0)
            completed_at = ch_d.get("completed_at")
            if completed_now:
                if not int(ch_d.get("is_completed") or 0):
                    completed_at = now
                    conn.execute(
                        "UPDATE home_challenges SET is_completed = 1, completed_at = ?, updated_at = ? WHERE id = ?",
                        (completed_at, now, int(ch_d["id"])),
                    )
                _award_event(
                    conn,
                    user_id,
                    "challenge_complete",
                    CHALLENGE_REWARD_XP,
                    f"Challenge complete: {ch_d['title']}",
                    f"challenge_month:{user_id}:{ym}:{metric}",
                    {"challenge_id": int(ch_d["id"]), "month": ym, "metric": metric},
                )

            if ym == display_month:
                progress_pct = round(min(100.0, (current_val / target) * 100.0), 1) if target > 0 else 0.0
                challenges_out.append(
                    {
                        "id": int(ch_d["id"]),
                        "month": ym,
                        "title": ch_d["title"],
                        "metric": metric,
                        "target_value": target,
                        "current_value": current_val,
                        "progress_pct": progress_pct,
                        "reward_xp": CHALLENGE_REWARD_XP,
                        "status": status,
                        "is_completed": is_comp,
                        "completed_at": completed_at,
                    }
                )

        _check_level_badges(conn, user_id)

        # Reload final state, badges, recent events, and quest signals
        state = dict(conn.execute("SELECT * FROM gamification_state WHERE user_id = ?", (int(user_id),)).fetchone())
        badge_rows = {
            r["badge_key"]: r["unlocked_at"]
            for r in conn.execute(
                "SELECT badge_key, unlocked_at FROM gamification_badges WHERE user_id = ?", (int(user_id),)
            ).fetchall()
        }
        event_rows = [
            {
                "id": int(r["id"]),
                "event_type": r["event_type"],
                "xp": int(r["xp"]),
                "label": r["label"],
                "created_at": r["created_at"],
            }
            for r in conn.execute(
                """
                SELECT id, event_type, xp, label, created_at
                FROM gamification_events
                WHERE user_id = ?
                ORDER BY id DESC
                LIMIT 20
                """,
                (int(user_id),),
            ).fetchall()
        ]

        needs_review_count = _count_visible_needs_review(conn, user_id)
        review_zero_today = _has_event(conn, f"review_zero:{user_id}:{d_iso}")
        unpaid_bills_count = int(
            conn.execute(
                "SELECT COUNT(*) AS cnt FROM bills WHERE status IN ('pending', 'partial') AND (is_shared = 1 OR assigned_to_user_id = ?)",
                (int(user_id),),
            ).fetchone()["cnt"]
        )
        bill_quest_done = _has_event(conn, f"quest:{user_id}:bill_crusher:{wk}")
        balance_quest_done = _has_event(conn, f"quest:{user_id}:balance_check:{wk}")
        unsettled_splits_count = int(
            conn.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM splits s
                JOIN transactions t ON t.id = s.transaction_id
                JOIN accounts a ON a.id = t.account_id
                WHERE s.is_settled = 0
                  AND (a.owner_type = 'joint' OR t.is_shared = 1 OR t.owner_user_id = ? OR s.created_by_user_id = ? OR s.paid_by_user_id = ?)
                """,
                (int(user_id), int(user_id), int(user_id)),
            ).fetchone()["cnt"]
        )
        split_quest_done = _has_event(conn, f"quest:{user_id}:split_settler:{wk}")

    # Build prioritized live quest cards
    quests: list[dict[str, Any]] = [
        {
            "key": "daily_pulse",
            "period": "daily",
            "title": "Daily Pulse",
            "description": "Claim today's check-in to build your streak.",
            "xp": CHECKIN_BASE_XP,
            "completed": state.get("last_checkin_date") == d_iso,
            "status": "completed" if state.get("last_checkin_date") == d_iso else "active",
            "action_tab": "overview",
        }
    ]
    if needs_review_count > 0 or review_zero_today:
        quests.append(
            {
                "key": "clear_review",
                "period": "daily",
                "title": "Clear Needs Review",
                "description": f"{needs_review_count} item(s) waiting for review." if needs_review_count > 0 else "Inbox cleared today.",
                "xp": 25,
                "completed": needs_review_count == 0 and review_zero_today,
                "status": "completed" if (needs_review_count == 0 and review_zero_today) else "active",
                "action_tab": "transactions",
            }
        )
    if unpaid_bills_count > 0 or bill_quest_done:
        quests.append(
            {
                "key": "bill_crusher",
                "period": "weekly",
                "title": "Bill Crusher",
                "description": f"{unpaid_bills_count} unpaid bill(s) open." if unpaid_bills_count > 0 else "Paid a bill this week.",
                "xp": 35,
                "completed": bill_quest_done,
                "status": "completed" if bill_quest_done else "active",
                "action_tab": "bills",
            }
        )
    quests.append(
        {
            "key": "balance_check",
            "period": "weekly",
            "title": "Balance Check",
            "description": "Log a snapshot or refresh market / FX prices this week.",
            "xp": 25,
            "completed": balance_quest_done,
            "status": "completed" if balance_quest_done else "active",
            "action_tab": "insights",
        }
    )
    if real_budgets:
        any_over = any(b["status"] == "over" for b in real_budgets)
        quests.append(
            {
                "key": "budget_guardian",
                "period": "monthly",
                "title": "Budget Guardian",
                "description": "Keep all active budgets under 100% until month-end." if not any_over else "One or more budgets are over limit.",
                "xp": 50,
                "completed": False,
                "status": "over" if any_over else "on_track",
                "action_tab": "overview",
            }
        )
    if unsettled_splits_count > 0 or split_quest_done:
        quests.append(
            {
                "key": "split_settler",
                "period": "weekly",
                "title": "Split Settler",
                "description": f"{unsettled_splits_count} split(s) awaiting settlement." if unsettled_splits_count > 0 else "Settled a split this week.",
                "xp": 30,
                "completed": split_quest_done,
                "status": "completed" if split_quest_done else "active",
                "action_tab": "splits",
            }
        )

    badges = [
        {
            **b,
            "unlocked": b["key"] in badge_rows,
            "unlocked_at": badge_rows.get(b["key"]),
        }
        for b in BADGE_DEFS
    ]
    level_info = compute_level(int(state["total_xp"]))

    return {
        "month": display_month,
        "today": d_iso,
        "state": state,
        "level": level_info,
        "streaks": {
            "checkin": int(state["checkin_streak"]),
            "longest_checkin": int(state["longest_checkin_streak"]),
            "review_zero": int(state["review_zero_streak"]),
            "ontime_bills": int(state["ontime_bill_streak"]),
            "longest_bills": int(state["longest_bill_streak"]),
            "under_budget": int(state["under_budget_streak"]),
            "longest_under_budget": int(state["longest_under_budget_streak"]),
        },
        "quests": quests,
        "badges": badges,
        "recent_events": event_rows,
        "challenges": challenges_out,
        "preferences": {
            "motion_mode": state["motion_mode"],
            "sound_enabled": bool(state["sound_enabled"]),
        },
    }
