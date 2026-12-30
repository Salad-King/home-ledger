from __future__ import annotations

import hashlib
import math
import re
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any

from .db import Database, utc_now

DEFAULT_WINDOW_MINUTES = 45
DEFAULT_RADIUS_METERS = 150

# Android Timeline.json format: "12.9716°, 77.5946°" (also tolerates missing degree sign)
_ANDROID_LATLNG_RE = re.compile(
    r"^\s*(-?\d+(?:\.\d+)?)\s*°?\s*,\s*(-?\d+(?:\.\d+)?)\s*°?\s*$"
)
# iOS location-history.json format: "geo:12.971600,-77.594600"
_IOS_GEO_RE = re.compile(
    r"^\s*geo:(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$", re.IGNORECASE
)

_SEMANTIC_LABELS = {
    "HOME": "Home",
    "WORK": "Work",
    "INFERRED_HOME": "Home",
    "INFERRED_WORK": "Work",
    "ALIEN_HOME": "Home",
    "SEARCHED_ADDRESS": "Searched Place",
    "UNKNOWN": "",
}


def parse_latlng(raw: str | None) -> tuple[float, float] | None:
    if not raw or not isinstance(raw, str):
        return None
    for rx in (_IOS_GEO_RE, _ANDROID_LATLNG_RE):
        m = rx.match(raw)
        if m:
            lat, lng = float(m.group(1)), float(m.group(2))
            if -90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0:
                return (round(lat, 6), round(lng, 6))
    return None


def get_local_tz() -> timezone:
    """Resolve configured local timezone (honors TZ=Asia/Kolkata even in slim containers without tzdata)."""
    import os
    tz_name = (os.environ.get("TZ") or "").strip()
    if tz_name:
        try:
            from zoneinfo import ZoneInfo
            return ZoneInfo(tz_name)  # type: ignore[return-value]
        except Exception:
            if tz_name in ("Asia/Kolkata", "Asia/Calcutta", "IST"):
                return timezone(timedelta(hours=5, minutes=30))
    return datetime.now().astimezone().tzinfo or timezone.utc  # type: ignore[return-value]


def parse_iso_timestamp(raw: str | None) -> tuple[str, int] | None:
    """Parse ISO-8601 or RFC-2822 timestamp -> (iso_utc_str, epoch_seconds)."""
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s:
        return None
    dt: datetime | None = None
    try:
        iso = s[:-1] + "+00:00" if s.endswith("Z") else s
        dt = datetime.fromisoformat(iso)
    except ValueError:
        try:
            dt = parsedate_to_datetime(s)
        except Exception:
            dt = None
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=get_local_tz())
    utc_dt = dt.astimezone(timezone.utc)
    return (utc_dt.isoformat(timespec="seconds"), int(utc_dt.timestamp()))


def haversine_meters(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6_371_000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.asin(min(1.0, math.sqrt(a)))


def _friendly_semantic(semantic_type: str) -> str:
    key = (semantic_type or "").strip().upper()
    if key in _SEMANTIC_LABELS:
        return _SEMANTIC_LABELS[key]
    return key.replace("_", " ").title() if key else ""


def extract_visits_from_payload(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract normalized visit segments from Android, iOS, or legacy Takeout JSON."""
    visits: list[dict[str, Any]] = []

    # 1. Android Timeline.json & iOS location-history.json (`semanticSegments`)
    segments = payload.get("semanticSegments")
    if isinstance(segments, list):
        for seg in segments:
            if not isinstance(seg, dict):
                continue
            visit = seg.get("visit")
            if not isinstance(visit, dict):
                continue
            start_parsed = parse_iso_timestamp(seg.get("startTime"))
            end_parsed = parse_iso_timestamp(seg.get("endTime"))
            if not start_parsed or not end_parsed:
                continue
            top = visit.get("topCandidate") or {}
            if not isinstance(top, dict):
                top = {}
            loc_obj = top.get("placeLocation") or {}
            raw_latlng = (
                loc_obj.get("latLng") if isinstance(loc_obj, dict) else (loc_obj if isinstance(loc_obj, str) else "")
            )
            coords = parse_latlng(raw_latlng)
            if coords is None:
                continue
            lat, lng = coords
            source = "ios_timeline" if isinstance(raw_latlng, str) and raw_latlng.strip().lower().startswith("geo:") else "android_timeline"
            sem_type = str(top.get("semanticType") or "").strip().upper()
            place_id = str(top.get("placeId") or "").strip()
            prob = visit.get("probability")
            try:
                prob_val = round(float(prob), 4) if prob is not None else 0.0
            except (TypeError, ValueError):
                prob_val = 0.0
            start_iso, start_ep = start_parsed
            end_iso, end_ep = end_parsed
            if end_ep < start_ep:
                start_ep, end_ep = end_ep, start_ep
                start_iso, end_iso = end_iso, start_iso
            visits.append(
                {
                    "start_time": start_iso,
                    "end_time": end_iso,
                    "start_epoch": start_ep,
                    "end_epoch": end_ep,
                    "lat": lat,
                    "lng": lng,
                    "semantic_type": sem_type,
                    "place_id": place_id,
                    "place_label": _friendly_semantic(sem_type),
                    "probability": prob_val,
                    "source": source,
                }
            )

    # 2. Legacy Google Takeout Semantic Location History (`timelineObjects[].placeVisit`)
    tl_objs = payload.get("timelineObjects")
    if isinstance(tl_objs, list):
        for obj in tl_objs:
            if not isinstance(obj, dict):
                continue
            pv = obj.get("placeVisit")
            if not isinstance(pv, dict):
                continue
            dur = pv.get("duration") or {}
            start_parsed = parse_iso_timestamp(dur.get("startTimestamp")) or _parse_ms_timestamp(dur.get("startTimestampMs"))
            end_parsed = parse_iso_timestamp(dur.get("endTimestamp")) or _parse_ms_timestamp(dur.get("endTimestampMs"))
            if not start_parsed or not end_parsed:
                continue
            loc = pv.get("location") or {}
            if not isinstance(loc, dict):
                continue
            lat_e7 = loc.get("latitudeE7")
            lng_e7 = loc.get("longitudeE7")
            if lat_e7 is None or lng_e7 is None:
                continue
            lat = round(float(lat_e7) / 1e7, 6)
            lng = round(float(lng_e7) / 1e7, 6)
            if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
                continue
            sem_type = str(loc.get("semanticType") or "").strip().upper()
            place_name = str(loc.get("name") or "").strip()
            place_addr = str(loc.get("address") or "").strip()
            label = place_name or place_addr.split(",")[0].strip() or _friendly_semantic(sem_type)
            conf = pv.get("visitConfidence")
            try:
                prob_val = round(float(conf) / 100.0, 4) if conf is not None else 0.0
            except (TypeError, ValueError):
                prob_val = 0.0
            start_iso, start_ep = start_parsed
            end_iso, end_ep = end_parsed
            if end_ep < start_ep:
                start_ep, end_ep = end_ep, start_ep
                start_iso, end_iso = end_iso, start_iso
            visits.append(
                {
                    "start_time": start_iso,
                    "end_time": end_iso,
                    "start_epoch": start_ep,
                    "end_epoch": end_ep,
                    "lat": lat,
                    "lng": lng,
                    "semantic_type": sem_type,
                    "place_id": str(loc.get("placeId") or "").strip(),
                    "place_label": label[:120],
                    "probability": prob_val,
                    "source": "takeout_semantic",
                }
            )

    return visits


def _parse_ms_timestamp(raw: Any) -> tuple[str, int] | None:
    if raw is None or raw == "":
        return None
    try:
        ep = int(int(raw) // 1000)
        dt = datetime.fromtimestamp(ep, tz=timezone.utc)
        return (dt.isoformat(timespec="seconds"), ep)
    except (TypeError, ValueError, OSError):
        return None


def _match_saved_place(
    saved_places: list[dict[str, Any]],
    lat: float,
    lng: float,
    place_id: str = "",
) -> str:
    if place_id:
        for sp in saved_places:
            if sp.get("place_id") and sp["place_id"] == place_id:
                return sp["label"]
    best_label = ""
    best_dist = float("inf")
    for sp in saved_places:
        dist = haversine_meters(lat, lng, float(sp["lat"]), float(sp["lng"]))
        radius = float(sp.get("radius_m") or DEFAULT_RADIUS_METERS)
        if dist <= radius and dist < best_dist:
            best_dist = dist
            best_label = sp["label"]
    return best_label


def import_timeline_data(
    db: Database,
    user_id: int,
    payload: dict[str, Any],
    correlate: bool = True,
    window_minutes: int = DEFAULT_WINDOW_MINUTES,
    start_date_cutoff: str = "",
) -> dict[str, Any]:
    """Import Google Maps Timeline visits for one user (strictly private to user_id)."""
    visits = extract_visits_from_payload(payload)
    if start_date_cutoff:
        cut_parsed = parse_iso_timestamp(f"{start_date_cutoff}T00:00:00+00:00")
        if cut_parsed:
            min_ep = cut_parsed[1] - 86400  # 1-day slack for timezone offset
            visits = [v for v in visits if v["end_epoch"] >= min_ep]

    with db.read() as conn:
        saved_places = [
            dict(r)
            for r in conn.execute("SELECT * FROM saved_places WHERE user_id = ?", (user_id,)).fetchall()
        ]

    now = utc_now()
    inserted = 0
    skipped = 0
    with db.write() as conn:
        for v in visits:
            custom_label = _match_saved_place(saved_places, v["lat"], v["lng"], v["place_id"])
            eff_label = custom_label or v["place_label"]
            dhash = hashlib.sha256(
                f"{user_id}|{v['start_epoch']}|{v['end_epoch']}|{v['lat']:.5f}|{v['lng']:.5f}".encode("utf-8")
            ).hexdigest()
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO timeline_visits(
                    user_id, start_time, end_time, start_epoch, end_epoch,
                    lat, lng, semantic_type, place_id, place_label,
                    probability, source, dedup_hash, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    v["start_time"],
                    v["end_time"],
                    v["start_epoch"],
                    v["end_epoch"],
                    v["lat"],
                    v["lng"],
                    v["semantic_type"],
                    v["place_id"],
                    eff_label,
                    v["probability"],
                    v["source"],
                    dhash,
                    now,
                ),
            )
            if cur.rowcount > 0:
                inserted += 1
            else:
                skipped += 1

    corr_result = None
    if correlate:
        corr_result = correlate_user_transactions(db, user_id, window_minutes=window_minutes, overwrite=True)

    return {
        "ok": True,
        "parsed_visits": len(visits),
        "inserted": inserted,
        "skipped_duplicates": skipped,
        "correlation": corr_result,
    }


def _resolve_txn_epoch(
    txn_date: str,
    txn_time: str,
    received_at: str,
) -> tuple[int | None, bool]:
    """Return (epoch_seconds, has_time). Prefers explicit txn_date+txn_time, then email received_at."""
    # Explicit txn_time extracted from email body (HH:MM)
    if txn_date and txn_time and re.match(r"^\d{1,2}:\d{2}", txn_time.strip()):
        hhmm = txn_time.strip()[:5]
        # Prefer timezone offset from received_at if present, else host local tz
        tz_info = None
        if received_at:
            rp = parse_iso_timestamp(received_at)
            if rp:
                try:
                    dt_r = parsedate_to_datetime(received_at)
                    tz_info = dt_r.tzinfo
                except Exception:
                    try:
                        iso_r = received_at[:-1] + "+00:00" if received_at.endswith("Z") else received_at
                        tz_info = datetime.fromisoformat(iso_r).tzinfo
                    except Exception:
                        tz_info = None
        if tz_info is None:
            tz_info = get_local_tz()
        try:
            dt = datetime.fromisoformat(f"{txn_date}T{hhmm}:00").replace(tzinfo=tz_info)
            return (int(dt.astimezone(timezone.utc).timestamp()), True)
        except ValueError:
            pass

    # Fallback: IMAP Date header timestamp (only if within 2 days of txn_date)
    if received_at:
        parsed = parse_iso_timestamp(received_at)
        if parsed and ("T" in received_at or ":" in received_at):
            ep = parsed[1]
            if txn_date:
                try:
                    local_d = datetime.fromtimestamp(ep, tz=get_local_tz()).date()
                    if abs((local_d - date.fromisoformat(txn_date)).days) <= 2:
                        return (ep, True)
                except ValueError:
                    pass
            else:
                return (ep, True)

    return (None, False)


def _match_visit_for_txn(
    visits: list[dict[str, Any]],
    txn_date: str,
    txn_epoch: int | None,
    has_time: bool,
    window_minutes: int,
) -> tuple[dict[str, Any] | None, str, int | None]:
    """Find best matching visit: (visit_row, match_type, offset_min)."""
    if not visits:
        return (None, "", None)

    if has_time and txn_epoch is not None:
        # 1. Exact containment inside a visit window
        containing = [v for v in visits if int(v["start_epoch"]) <= txn_epoch <= int(v["end_epoch"])]
        if containing:
            containing.sort(key=lambda x: (-float(x.get("probability") or 0.0), int(x["end_epoch"]) - int(x["start_epoch"])))
            return (containing[0], "exact", 0)

        # 2. Nearest visit boundary within window_minutes
        max_sec = max(1, window_minutes) * 60
        best_v = None
        best_diff = max_sec + 1
        for v in visits:
            ds = abs(txn_epoch - int(v["start_epoch"]))
            de = abs(txn_epoch - int(v["end_epoch"]))
            diff = min(ds, de)
            if diff <= max_sec and diff < best_diff:
                best_diff = diff
                best_v = v
        if best_v is not None:
            return (best_v, "nearby", int(round(best_diff / 60.0)))
        return (None, "", None)

    # 3. Date-only fallback when no timestamp is available
    if txn_date:
        try:
            day_start_dt = datetime.fromisoformat(f"{txn_date}T00:00:00").replace(
                tzinfo=get_local_tz()
            )
            d_start = int(day_start_dt.astimezone(timezone.utc).timestamp())
            d_end = d_start + 86400
            day_visits = [
                v for v in visits if int(v["start_epoch"]) < d_end and int(v["end_epoch"]) >= d_start
            ]
            if len(day_visits) == 1:
                return (day_visits[0], "same_day", None)
            # If multiple visits exist, prefer non-HOME visit only when clearly unique
            away = [v for v in day_visits if (v.get("semantic_type") or "").upper() not in ("HOME", "INFERRED_HOME")]
            if len(away) == 1:
                return (away[0], "same_day", None)
        except ValueError:
            pass
    return (None, "", None)


def _format_visit_label(visit: dict[str, Any], saved_places: list[dict[str, Any]]) -> str:
    custom = _match_saved_place(saved_places, float(visit["lat"]), float(visit["lng"]), visit.get("place_id") or "")
    if custom:
        return custom
    if (visit.get("place_label") or "").strip():
        return visit["place_label"].strip()
    sem = _friendly_semantic(visit.get("semantic_type") or "")
    if sem:
        return sem
    return f"{float(visit['lat']):.4f}, {float(visit['lng']):.4f}"


def correlate_user_transactions(
    db: Database,
    user_id: int,
    window_minutes: int = DEFAULT_WINDOW_MINUTES,
    overwrite: bool = True,
) -> dict[str, Any]:
    """Correlate a user's visible transactions (own personal + joint not claimed by partner) with their Timeline visits."""
    with db.read() as conn:
        visits = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM timeline_visits WHERE user_id = ? ORDER BY start_epoch ASC",
                (user_id,),
            ).fetchall()
        ]
        saved_places = [
            dict(r)
            for r in conn.execute("SELECT * FROM saved_places WHERE user_id = ?", (user_id,)).fetchall()
        ]
        txns = [
            dict(r)
            for r in conn.execute(
                """
                SELECT t.id, t.txn_date, t.txn_time, t.owner_user_id, t.location_visit_user_id,
                       e.received_at, a.owner_type AS acct_owner_type
                FROM transactions t
                JOIN accounts a ON a.id = t.account_id
                LEFT JOIN email_logs e ON e.id = t.raw_email_id
                WHERE (t.owner_user_id = ?)
                   OR (a.owner_type = 'joint' AND (t.location_visit_user_id IS NULL OR t.location_visit_user_id = ?))
                ORDER BY t.txn_date DESC, t.id DESC
                """,
                (user_id, user_id),
            ).fetchall()
        ]

    matched_exact = 0
    matched_nearby = 0
    matched_day = 0
    now = utc_now()

    if not visits:
        return {"total_checked": len(txns), "matched": 0, "exact": 0, "nearby": 0, "same_day": 0}

    with db.write() as conn:
        for t in txns:
            if not overwrite and t.get("location_visit_user_id") == user_id:
                continue
            ep, has_time = _resolve_txn_epoch(t.get("txn_date") or "", t.get("txn_time") or "", t.get("received_at") or "")
            visit, mtype, offset_min = _match_visit_for_txn(visits, t.get("txn_date") or "", ep, has_time, window_minutes)
            if visit is None:
                if overwrite and t.get("location_visit_user_id") == user_id:
                    conn.execute(
                        "UPDATE transactions SET location_lat = NULL, location_lng = NULL, location_label = '', "
                        "location_semantic_type = '', location_place_id = '', location_match_type = '', "
                        "location_offset_min = NULL, location_visit_id = NULL, location_visit_user_id = NULL, "
                        "updated_at = ? WHERE id = ?",
                        (now, t["id"]),
                    )
                continue
            label = _format_visit_label(visit, saved_places)
            conn.execute(
                "UPDATE transactions SET location_lat = ?, location_lng = ?, location_label = ?, "
                "location_semantic_type = ?, location_place_id = ?, location_match_type = ?, "
                "location_offset_min = ?, location_visit_id = ?, location_visit_user_id = ?, "
                "updated_at = ? WHERE id = ?",
                (
                    float(visit["lat"]),
                    float(visit["lng"]),
                    label,
                    visit.get("semantic_type") or "",
                    visit.get("place_id") or "",
                    mtype,
                    offset_min,
                    int(visit["id"]),
                    user_id,
                    now,
                    t["id"],
                ),
            )
            if mtype == "exact":
                matched_exact += 1
            elif mtype == "nearby":
                matched_nearby += 1
            else:
                matched_day += 1

    return {
        "total_checked": len(txns),
        "matched": matched_exact + matched_nearby + matched_day,
        "exact": matched_exact,
        "nearby": matched_nearby,
        "same_day": matched_day,
    }


def correlate_single_transaction(
    db: Database,
    txn_id: int,
    user_id: int,
    window_minutes: int = DEFAULT_WINDOW_MINUTES,
) -> dict[str, Any] | None:
    """Lightweight hook invoked when a new transaction is ingested via email."""
    with db.read() as conn:
        t = conn.execute(
            """
            SELECT t.id, t.txn_date, t.txn_time, t.owner_user_id, e.received_at
            FROM transactions t
            LEFT JOIN email_logs e ON e.id = t.raw_email_id
            WHERE t.id = ?
            """,
            (txn_id,),
        ).fetchone()
        if not t:
            return None
        ep, has_time = _resolve_txn_epoch(t["txn_date"] or "", t["txn_time"] or "", t["received_at"] or "")
        # Narrow DB lookup to ±1 day around txn_date
        try:
            d0 = datetime.fromisoformat(f"{t['txn_date']}T00:00:00+00:00")
            lo = int((d0 - timedelta(days=2)).timestamp())
            hi = int((d0 + timedelta(days=3)).timestamp())
        except Exception:
            return None
        visits = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM timeline_visits WHERE user_id = ? AND end_epoch >= ? AND start_epoch <= ?",
                (user_id, lo, hi),
            ).fetchall()
        ]
        if not visits:
            return None
        saved_places = [
            dict(r)
            for r in conn.execute("SELECT * FROM saved_places WHERE user_id = ?", (user_id,)).fetchall()
        ]

    visit, mtype, offset_min = _match_visit_for_txn(visits, t["txn_date"] or "", ep, has_time, window_minutes)
    if visit is None:
        return None
    label = _format_visit_label(visit, saved_places)
    with db.write() as conn:
        conn.execute(
            "UPDATE transactions SET location_lat = ?, location_lng = ?, location_label = ?, "
            "location_semantic_type = ?, location_place_id = ?, location_match_type = ?, "
            "location_offset_min = ?, location_visit_id = ?, location_visit_user_id = ?, "
            "updated_at = ? WHERE id = ?",
            (
                float(visit["lat"]),
                float(visit["lng"]),
                label,
                visit.get("semantic_type") or "",
                visit.get("place_id") or "",
                mtype,
                offset_min,
                int(visit["id"]),
                user_id,
                utc_now(),
                txn_id,
            ),
        )
    return {"transaction_id": txn_id, "label": label, "match_type": mtype, "offset_min": offset_min}


def get_timeline_status(db: Database, user_id: int) -> dict[str, Any]:
    with db.read() as conn:
        agg = conn.execute(
            """
            SELECT COUNT(*) AS visit_count,
                   MIN(start_time) AS earliest,
                   MAX(end_time) AS latest
            FROM timeline_visits
            WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()
        matched_cnt = conn.execute(
            "SELECT COUNT(*) AS cnt FROM transactions WHERE location_visit_user_id = ?",
            (user_id,),
        ).fetchone()["cnt"]
        places = [
            dict(r)
            for r in conn.execute(
                "SELECT id, label, lat, lng, radius_m, place_id, created_at FROM saved_places WHERE user_id = ? ORDER BY label ASC",
                (user_id,),
            ).fetchall()
        ]
    return {
        "visit_count": int(agg["visit_count"] or 0),
        "earliest": agg["earliest"] or "",
        "latest": agg["latest"] or "",
        "matched_transactions": int(matched_cnt or 0),
        "saved_places": places,
    }


def get_place_spend_summary(db: Database, user_id: int, month: str | None = None) -> list[dict[str, Any]]:
    """Aggregate current user's genuine expense debits by correlated Timeline place."""
    ym = (month or "").strip()
    where = [
        "t.location_visit_user_id = ?",
        "t.category_type = 'expense'",
        "t.direction = 'debit'",
        "t.location_lat IS NOT NULL",
        "t.location_lng IS NOT NULL",
    ]
    params: list[Any] = [user_id]
    if ym:
        where.append("t.txn_date LIKE ?")
        params.append(f"{ym}%")

    with db.read() as conn:
        rows = conn.execute(
            f"""
            SELECT t.id, t.amount, t.currency, t.merchant, t.txn_date,
                   t.location_lat, t.location_lng, t.location_label, t.location_semantic_type
            FROM transactions t
            WHERE {' AND '.join(where)}
              AND t.id NOT IN (
                  SELECT st.transaction_id
                  FROM story_transactions st
                  JOIN stories s ON s.id = st.story_id
                  WHERE s.exclude_from_totals = 1
              )
            ORDER BY t.txn_date DESC
            """,
            params,
        ).fetchall()

    grouped: dict[str, dict[str, Any]] = {}
    for r in rows:
        lat = float(r["location_lat"])
        lng = float(r["location_lng"])
        label = (r["location_label"] or "").strip() or f"{lat:.4f}, {lng:.4f}"
        # Cluster by custom label if set, else ~110m grid (3 decimals)
        key = f"label:{label.lower()}" if (r["location_label"] or "").strip() else f"geo:{lat:.3f},{lng:.3f}"
        g = grouped.get(key)
        if g is None:
            g = {
                "label": label,
                "lat": lat,
                "lng": lng,
                "semantic_type": r["location_semantic_type"] or "",
                "total_spent": 0.0,
                "txn_count": 0,
                "currency": r["currency"] or "INR",
                "merchants": [],
            }
            grouped[key] = g
        g["total_spent"] = round(g["total_spent"] + float(r["amount"]), 2)
        g["txn_count"] += 1
        if r["merchant"] and r["merchant"] not in g["merchants"] and len(g["merchants"]) < 4:
            g["merchants"].append(r["merchant"])

    return sorted(grouped.values(), key=lambda x: -x["total_spent"])


def get_map_transactions(
    db: Database,
    user_id: int,
    month: str | None = None,
    scope: str = "all",
    include_all_types: bool = False,
) -> dict[str, Any]:
    """Return clustered map pins with full transaction details for the current user only."""
    ym = (month or "").strip()
    base_where = [
        "t.location_visit_user_id = ?",
        "t.location_lat IS NOT NULL",
        "t.location_lng IS NOT NULL",
        "t.id NOT IN (SELECT st.transaction_id FROM story_transactions st JOIN stories s ON s.id = st.story_id WHERE s.exclude_from_totals = 1)",
    ]
    unmatched_where = [
        "(t.owner_user_id = ? OR a.owner_type = 'joint')",
        "(t.location_visit_user_id IS NULL OR t.location_visit_user_id != ?)",
        "t.id NOT IN (SELECT st.transaction_id FROM story_transactions st JOIN stories s ON s.id = st.story_id WHERE s.exclude_from_totals = 1)",
    ]
    params: list[Any] = [user_id]
    un_params: list[Any] = [user_id, user_id]

    if ym:
        base_where.append("t.txn_date LIKE ?")
        params.append(f"{ym}%")
        unmatched_where.append("t.txn_date LIKE ?")
        un_params.append(f"{ym}%")

    if scope == "home":
        base_where.append("(a.owner_type = 'joint' OR t.is_shared = 1)")
        unmatched_where.append("(a.owner_type = 'joint' OR t.is_shared = 1)")
    elif scope == "personal":
        base_where.append("(a.owner_type = 'personal' AND a.owner_user_id = ?)")
        params.append(user_id)
        unmatched_where.append("(a.owner_type = 'personal' AND a.owner_user_id = ?)")
        un_params.append(user_id)

    if not include_all_types:
        base_where.append("t.category_type = 'expense' AND t.direction = 'debit'")
        unmatched_where.append("t.category_type = 'expense' AND t.direction = 'debit'")
    else:
        base_where.append("NOT (COALESCE(t.transfer_kind, '') = 'card_payment' AND t.direction = 'credit' AND t.category_type = 'self_transfer')")
        unmatched_where.append("NOT (COALESCE(t.transfer_kind, '') = 'card_payment' AND t.direction = 'credit' AND t.category_type = 'self_transfer')")

    with db.read() as conn:
        rows = conn.execute(
            f"""
            SELECT t.id, t.txn_date, t.txn_time, t.amount, t.currency, t.direction,
                   t.category_type, t.category, t.merchant, t.description, t.is_shared,
                   t.location_lat, t.location_lng, t.location_label, t.location_semantic_type,
                   t.location_place_id, t.location_match_type, t.location_offset_min,
                   a.name AS account_name, a.identifier AS account_identifier,
                   a.owner_type AS account_owner_type
            FROM transactions t
            JOIN accounts a ON a.id = t.account_id
            WHERE {' AND '.join(base_where)}
            ORDER BY t.txn_date DESC, t.id DESC
            """,
            params,
        ).fetchall()
        unmatched_cnt = conn.execute(
            f"""
            SELECT COUNT(*) AS cnt
            FROM transactions t
            JOIN accounts a ON a.id = t.account_id
            WHERE {' AND '.join(unmatched_where)}
            """,
            un_params,
        ).fetchone()["cnt"]

    grouped: dict[str, dict[str, Any]] = {}
    total_spent = 0.0
    for r in rows:
        lat = float(r["location_lat"])
        lng = float(r["location_lng"])
        raw_label = (r["location_label"] or "").strip()
        label = raw_label or f"{lat:.4f}, {lng:.4f}"
        key = f"label:{raw_label.lower()}" if raw_label else f"geo:{lat:.3f},{lng:.3f}"
        pin = grouped.get(key)
        if pin is None:
            pin = {
                "key": key,
                "label": label,
                "is_custom_label": bool(raw_label and raw_label.lower() not in ("home", "work", "searched place")),
                "lat": lat,
                "lng": lng,
                "semantic_type": r["location_semantic_type"] or "",
                "place_id": r["location_place_id"] or "",
                "currency": r["currency"] or "INR",
                "total_spent": 0.0,
                "total_in": 0.0,
                "txn_count": 0,
                "transactions": [],
            }
            grouped[key] = pin
        amt = float(r["amount"])
        if r["direction"] == "debit" and r["category_type"] == "expense":
            pin["total_spent"] = round(pin["total_spent"] + amt, 2)
            total_spent = round(total_spent + amt, 2)
        elif r["direction"] == "credit":
            pin["total_in"] = round(pin["total_in"] + amt, 2)
        pin["txn_count"] += 1
        pin["transactions"].append(
            {
                "id": int(r["id"]),
                "txn_date": r["txn_date"],
                "txn_time": r["txn_time"] or "",
                "amount": amt,
                "currency": r["currency"] or "INR",
                "direction": r["direction"],
                "category_type": r["category_type"],
                "category": r["category"],
                "merchant": r["merchant"],
                "description": r["description"] or "",
                "account_name": r["account_name"],
                "account_identifier": r["account_identifier"] or "",
                "is_shared": bool(r["is_shared"]),
                "location_lat": lat,
                "location_lng": lng,
                "location_label": raw_label,
                "location_place_id": r["location_place_id"] or "",
                "location_match_type": r["location_match_type"] or "",
                "location_offset_min": r["location_offset_min"],
            }
        )

    pins = sorted(grouped.values(), key=lambda x: (-x["total_spent"], -x["txn_count"]))
    return {
        "month": ym,
        "scope": scope,
        "include_all_types": include_all_types,
        "pins": pins,
        "stats": {
            "total_spent": round(total_spent, 2),
            "place_count": len(pins),
            "matched_txns": len(rows),
            "unmatched_txns": int(unmatched_cnt or 0),
        },
    }


def upsert_saved_place(
    db: Database,
    user_id: int,
    label: str,
    lat: float,
    lng: float,
    radius_m: float = DEFAULT_RADIUS_METERS,
    place_id: str = "",
) -> dict[str, Any]:
    clean_label = label.strip()[:80]
    rad = max(25.0, min(5000.0, float(radius_m or DEFAULT_RADIUS_METERS)))
    now = utc_now()
    with db.write() as conn:
        pid = conn.execute(
            "INSERT INTO saved_places(user_id, label, lat, lng, radius_m, place_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user_id, clean_label, round(lat, 6), round(lng, 6), rad, place_id.strip(), now),
        ).lastrowid
        # Retroactively apply custom label to matching visits & correlated transactions for this user
        visits = conn.execute(
            "SELECT id, lat, lng, place_id FROM timeline_visits WHERE user_id = ?",
            (user_id,),
        ).fetchall()
        relabeled_visits = 0
        for v in visits:
            if (place_id and v["place_id"] == place_id) or haversine_meters(lat, lng, float(v["lat"]), float(v["lng"])) <= rad:
                conn.execute("UPDATE timeline_visits SET place_label = ? WHERE id = ?", (clean_label, v["id"]))
                relabeled_visits += 1
        txns = conn.execute(
            "SELECT id, location_lat, location_lng, location_place_id FROM transactions "
            "WHERE location_visit_user_id = ? AND location_lat IS NOT NULL AND location_lng IS NOT NULL",
            (user_id,),
        ).fetchall()
        relabeled_txns = 0
        for t in txns:
            if (place_id and t["location_place_id"] == place_id) or haversine_meters(lat, lng, float(t["location_lat"]), float(t["location_lng"])) <= rad:
                conn.execute(
                    "UPDATE transactions SET location_label = ?, updated_at = ? WHERE id = ?",
                    (clean_label, now, t["id"]),
                )
                relabeled_txns += 1
    return {
        "id": int(pid),
        "label": clean_label,
        "lat": round(lat, 6),
        "lng": round(lng, 6),
        "radius_m": rad,
        "place_id": place_id.strip(),
        "relabeled_visits": relabeled_visits,
        "relabeled_transactions": relabeled_txns,
    }


def delete_saved_place(db: Database, user_id: int, saved_place_id: int) -> bool:
    with db.write() as conn:
        cur = conn.execute("DELETE FROM saved_places WHERE id = ? AND user_id = ?", (saved_place_id, user_id))
        return cur.rowcount > 0


def clear_user_timeline(db: Database, user_id: int) -> dict[str, int]:
    now = utc_now()
    with db.write() as conn:
        v_cur = conn.execute("DELETE FROM timeline_visits WHERE user_id = ?", (user_id,))
        t_cur = conn.execute(
            "UPDATE transactions SET location_lat = NULL, location_lng = NULL, location_label = '', "
            "location_semantic_type = '', location_place_id = '', location_match_type = '', "
            "location_offset_min = NULL, location_visit_id = NULL, location_visit_user_id = NULL, "
            "updated_at = ? WHERE location_visit_user_id = ?",
            (now, user_id),
        )
    return {"deleted_visits": v_cur.rowcount, "cleared_transactions": t_cur.rowcount}
