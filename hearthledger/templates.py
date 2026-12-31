from __future__ import annotations

import difflib
import hashlib
import re
from typing import Any

from .db import Database, utc_now

DEFAULT_SIMILARITY_THRESHOLD = 0.80
FINALIZE_PASS_THRESHOLD = 3

_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_EMAIL_RE = re.compile(r"\b[\w\.-]+@[\w\.-]+\.\w+\b")
_AMT_RE = re.compile(
    r"(?:₹|rs\.?|inr|usd|\$|eur|€|gbp|£)\s*[0-9][0-9,]*(?:\.[0-9]{1,2})?",
    re.IGNORECASE,
)
_DATETIME_RE = re.compile(
    r"\b\d{1,2}[\-\/\s](?:[A-Za-z]{3,9}|\d{1,2})[\-\/\s]\d{2,4}\b|\b\d{4}\-\d{2}\-\d{2}\b",
    re.IGNORECASE,
)
_TIME_RE = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\s*(?:am|pm|ist|utc|gmt)?\b", re.IGNORECASE)
_ACCT_RE = re.compile(r"\b(?:xx+|x+|\*+)\d{2,6}\b", re.IGNORECASE)
_REF_TOKEN_RE = re.compile(r"\b[A-Z0-9]{10,}\b")
_NUM_RE = re.compile(r"\b\d+(?:,\d+)*(?:\.\d+)?\b")
_SPACE_RE = re.compile(r"\s+")


def extract_sender_domain(sender: str) -> str:
    raw = (sender or "").strip().lower()
    if "<" in raw and ">" in raw:
        raw = raw.split("<", 1)[1].split(">", 1)[0].strip()
    if "@" in raw:
        return raw.split("@", 1)[1].strip()[:120]
    return raw[:120]


def build_email_template(sender: str, subject: str, body: str) -> tuple[str, str, str]:
    """Build a normalized structural skeleton for an email -> (template_hash, sender_domain, skeleton)."""
    domain = extract_sender_domain(sender)
    raw = f"{subject or ''}\n{(body or '')[:1500]}"
    text = _URL_RE.sub("<URL>", raw)
    text = _EMAIL_RE.sub("<EMAIL>", text)
    text = _AMT_RE.sub("<AMT>", text)
    text = _DATETIME_RE.sub("<DATE>", text)
    text = _TIME_RE.sub("<TIME>", text)
    text = _ACCT_RE.sub("<ACCT>", text)
    text = _REF_TOKEN_RE.sub("<REF>", text)
    text = _NUM_RE.sub("<NUM>", text)
    text = _SPACE_RE.sub(" ", text).strip().lower()[:1000]
    digest = hashlib.sha256(f"{domain}|{text}".encode("utf-8")).hexdigest()[:24]
    return digest, domain, text


def compute_similarity(skeleton_a: str, skeleton_b: str) -> float:
    """Hybrid structural similarity (SequenceMatcher + token Jaccard) in [0.0, 1.0]."""
    if not skeleton_a or not skeleton_b:
        return 0.0
    if skeleton_a == skeleton_b:
        return 1.0
    seq_ratio = difflib.SequenceMatcher(None, skeleton_a[:600], skeleton_b[:600]).ratio()
    toks_a = set(re.findall(r"[a-z<>]+", skeleton_a[:600]))
    toks_b = set(re.findall(r"[a-z<>]+", skeleton_b[:600]))
    if not toks_a or not toks_b:
        return round(seq_ratio, 4)
    jaccard = len(toks_a & toks_b) / len(toks_a | toks_b)
    return round((0.6 * seq_ratio) + (0.4 * jaccard), 4)


def find_best_template(
    db: Database,
    sender: str,
    subject: str,
    body: str,
    min_similarity: float = DEFAULT_SIMILARITY_THRESHOLD,
) -> tuple[dict[str, Any] | None, float]:
    """Find an exact template match (O(1)) or closest similar template (>= min_similarity)."""
    t_hash, domain, skeleton = build_email_template(sender, subject, body)
    with db.read() as conn:
        exact = conn.execute(
            "SELECT * FROM email_templates WHERE template_hash = ?",
            (t_hash,),
        ).fetchone()
        if exact:
            return dict(exact), 1.0
        candidates = conn.execute(
            "SELECT * FROM email_templates WHERE sender_domain = ? ORDER BY pass_count DESC, hits DESC LIMIT 50",
            (domain,),
        ).fetchall()
        if not candidates:
            candidates = conn.execute(
                "SELECT * FROM email_templates ORDER BY pass_count DESC, hits DESC LIMIT 50"
            ).fetchall()

    best_row: dict[str, Any] | None = None
    best_score = 0.0
    for row in candidates:
        score = compute_similarity(skeleton, row["skeleton"] or "")
        if score >= min_similarity and score > best_score:
            best_score = score
            best_row = dict(row)
    return best_row, best_score


def upsert_template_rule(
    db: Database,
    sender: str,
    subject: str,
    body: str,
    regex_rule_id: int | None,
    verdict: str = "",
) -> dict[str, Any]:
    """Create or update an email template fingerprint and optionally bind its verified regex rule."""
    t_hash, domain, skeleton = build_email_template(sender, subject, body)
    now = utc_now()
    with db.write() as conn:
        existing = conn.execute(
            "SELECT * FROM email_templates WHERE template_hash = ?",
            (t_hash,),
        ).fetchone()
        if existing:
            tid = int(existing["id"])
            pass_c = int(existing["pass_count"] or 0) + (1 if verdict == "pass" else 0)
            fail_c = int(existing["fail_count"] or 0) + (1 if verdict == "fail" else 0)
            hits = int(existing["hits"] or 0) + 1
            new_rule_id = regex_rule_id if regex_rule_id is not None else existing["regex_rule_id"]
            if verdict == "fail" and regex_rule_id is not None and regex_rule_id != existing["regex_rule_id"]:
                # Fresh replacement rule resets status to learning until it earns passes
                pass_c = 1
                fail_c = 0
                status = "learning"
            elif pass_c >= FINALIZE_PASS_THRESHOLD and fail_c == 0 and new_rule_id is not None:
                status = "finalized"
            elif verdict == "fail":
                status = "learning"
            else:
                status = existing["status"] or "learning"
            conn.execute(
                "UPDATE email_templates SET regex_rule_id = ?, hits = ?, pass_count = ?, fail_count = ?, "
                "status = ?, updated_at = ? WHERE id = ?",
                (new_rule_id, hits, pass_c, fail_c, status, now, tid),
            )
            return {
                "id": tid,
                "template_hash": t_hash,
                "regex_rule_id": new_rule_id,
                "status": status,
                "pass_count": pass_c,
                "fail_count": fail_c,
            }

        pass_c = 1 if verdict == "pass" else 0
        fail_c = 1 if verdict == "fail" else 0
        status = "learning"
        tid = int(
            conn.execute(
                "INSERT INTO email_templates(template_hash, sender_domain, skeleton, sample_subject, "
                "regex_rule_id, hits, pass_count, fail_count, status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?)",
                (t_hash, domain, skeleton, (subject or "")[:160], regex_rule_id, pass_c, fail_c, status, now, now),
            ).lastrowid
        )
        return {
            "id": tid,
            "template_hash": t_hash,
            "regex_rule_id": regex_rule_id,
            "status": status,
            "pass_count": pass_c,
            "fail_count": fail_c,
        }


def record_template_outcome(db: Database, template_id: int | None, verdict: str = "") -> None:
    if not template_id:
        return
    now = utc_now()
    with db.write() as conn:
        row = conn.execute("SELECT pass_count, fail_count, regex_rule_id, status FROM email_templates WHERE id = ?", (template_id,)).fetchone()
        if not row:
            return
        pass_c = int(row["pass_count"] or 0) + (1 if verdict == "pass" else 0)
        fail_c = int(row["fail_count"] or 0) + (1 if verdict == "fail" else 0)
        if verdict == "fail":
            status = "learning"
        elif pass_c >= FINALIZE_PASS_THRESHOLD and fail_c == 0 and row["regex_rule_id"] is not None:
            status = "finalized"
        else:
            status = row["status"] or "learning"
        conn.execute(
            "UPDATE email_templates SET hits = hits + 1, pass_count = ?, fail_count = ?, status = ?, updated_at = ? WHERE id = ?",
            (pass_c, fail_c, status, now, template_id),
        )


def seed_templates_from_logs(db: Database) -> dict[str, int]:
    """Backfill email_templates from already-parsed email_logs without touching any transactions/bills/splits."""
    with db.read() as conn:
        rows = conn.execute(
            """
            SELECT e.sender, e.subject, e.body_preview, e.matched_rule_id, e.judge_verdict
            FROM email_logs e
            JOIN regex_rules r ON r.id = e.matched_rule_id
            WHERE e.status IN ('parsed_txn', 'parsed_bill')
              AND e.matched_rule_id IS NOT NULL
              AND r.enabled = 1
            ORDER BY e.id ASC
            """
        ).fetchall()

    seen_ids: set[int] = set()
    for r in rows:
        verdict = (r["judge_verdict"] or "").strip().lower()
        res = upsert_template_rule(
            db,
            sender=r["sender"] or "",
            subject=r["subject"] or "",
            body=r["body_preview"] or "",
            regex_rule_id=int(r["matched_rule_id"]),
            verdict=verdict if verdict in ("pass", "fail") else "",
        )
        seen_ids.add(int(res["id"]))

    with db.read() as conn:
        totals = conn.execute(
            "SELECT COUNT(*) AS total, COALESCE(SUM(CASE WHEN status = 'finalized' THEN 1 ELSE 0 END), 0) AS finalized FROM email_templates"
        ).fetchone()
    return {
        "scanned_logs": len(rows),
        "unique_templates_touched": len(seen_ids),
        "total_templates": int(totals["total"] or 0),
        "finalized_templates": int(totals["finalized"] or 0),
    }
