#!/usr/bin/env python3
"""Read-only, zero-LLM-cost dry-run token & IMAP bandwidth estimator for HomeLedger.

- Connects to configured IMAP mailbox(es) with `readonly=True` (never marks read).
- Checks `RFC822.SIZE` first and skips messages > `--max-size-kb` (avoids downloading PDFs/attachments).
- Runs ONLY learned regex rules + built-in regex templates (NEVER calls OpenRouter, NEVER writes DB).
- Estimates tokens & USD cost for first execution:
  * Worst case: every regex miss calls LLM fallback + regex synthesis
  * Best case (after learning): 1 synthesis call per unique sender domain
  * Week 1 LLM-as-a-Judge: 100% of regex-parsed emails
  * Day 8+ LLM-as-a-Judge: capped at `judge_daily_sample_limit` (default 10/day)
"""
from __future__ import annotations

import argparse
import email
import imaplib
import os
import re
import sys
import time
from collections import Counter
from email.header import decode_header
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from hearthledger.config import Settings  # noqa: E402
from hearthledger.db import Database  # noqa: E402
from hearthledger.imap_sync import extract_email_text  # noqa: E402
from hearthledger.judge import load_enabled_rules  # noqa: E402
from hearthledger.parser import email_matches_filters, parse_email_regex, strip_html  # noqa: E402

# Live OpenRouter $/1M pricing reference (prompt, completion)
MODEL_PRICING = {
    "z-ai/glm-5.3-flash": (0.075, 0.25),
    "z-ai/glm-4.7-flash": (0.0605, 0.40),
    "google/gemini-2.5-flash-lite": (0.10, 0.40),
    "openai/gpt-5-nano": (0.05, 0.40),
    "openai/gpt-4o-mini": (0.15, 0.60),
    "z-ai/glm-5.3:free": (0.0, 0.0),
}

# Approximate prompt overhead tokens (system prompt + schema) and typical output tokens
FALLBACK_SYS_TOKENS = 420
FALLBACK_OUT_TOKENS = 260
SYNTH_SYS_TOKENS = 380
SYNTH_OUT_TOKENS = 340
JUDGE_SYS_TOKENS = 260
JUDGE_OUT_TOKENS = 260


def _decode_mime(val: str | None) -> str:
    if not val:
        return ""
    out = []
    for chunk, charset in decode_header(val):
        if isinstance(chunk, bytes):
            try:
                out.append(chunk.decode(charset or "utf-8", errors="replace"))
            except LookupError:
                out.append(chunk.decode("utf-8", errors="replace"))
        else:
            out.append(chunk)
    return "".join(out).strip()


def _sender_domain(sender: str) -> str:
    m = re.search(r"@([A-Za-z0-9.\-]+)", sender or "")
    return m.group(1).lower() if m else (sender or "unknown")[:40].lower()


def _estimate_tokens(text: str) -> int:
    # ~4 chars per token approximation
    return max(1, len(text) // 4)


def _cost_usd(in_tok: int, out_tok: int, model: str) -> float:
    p_in, p_out = MODEL_PRICING.get(model, (0.10, 0.40))
    return (in_tok / 1_000_000) * p_in + (out_tok / 1_000_000) * p_out


def _parse_size(meta_line: bytes) -> int:
    m = re.search(rb"RFC822\.SIZE\s+(\d+)", meta_line)
    return int(m.group(1)) if m else 0


def run_dry_run(
    max_emails: int = 100,
    mailbox_id: int | None = None,
    max_size_kb: int = 512,
    throttle_ms: int = 50,
    only_new: bool = False,
) -> int:
    settings = Settings.from_env()
    db = Database(settings.db_path)
    rules = load_enabled_rules(db)
    active_model = db.get_setting("openrouter_model", "").strip() or settings.openrouter_model
    judge_cap = int(db.get_setting("judge_daily_sample_limit", "10") or 10)

    with db.read() as conn:
        if mailbox_id:
            mbs = [dict(r) for r in conn.execute("SELECT * FROM mailboxes WHERE id = ?", (mailbox_id,)).fetchall()]
        else:
            mbs = [dict(r) for r in conn.execute("SELECT * FROM mailboxes WHERE enabled = 1 ORDER BY id ASC").fetchall()]

    if not mbs:
        print("No mailboxes configured in DB.")
        db.close()
        return 1

    print(f"Dry-run (REGEX ONLY — $0 spent, DB untouched)")
    print(f"Active model: {active_model} | Active learned rules: {len(rules)} | Cap per mailbox: {max_emails}")
    print(f"Skipping messages > {max_size_kb} KB to keep IMAP download light (Gmail limit ~2,500 MB/day).")
    print("=" * 72)

    total_bytes = 0
    grand_scanned = 0
    grand_skipped_size = 0
    grand_filtered_out = 0
    grand_skipped_noise = 0
    grand_learned = 0
    grand_builtin = 0
    grand_misses = 0
    miss_domains: Counter[str] = Counter()

    fallback_in_tok = 0
    fallback_out_tok = 0
    synth_in_tok = 0
    synth_out_tok = 0
    judge_in_tok = 0
    judge_out_tok = 0

    for mb in mbs:
        pw = os.environ.get(mb.get("password_env") or "", "") or mb.get("password_value") or ""
        if not pw:
            print(f"[{mb['label']}] SKIPPED — missing password env var '{mb.get('password_env')}'")
            continue

        client = None
        try:
            client = (
                imaplib.IMAP4_SSL(mb["imap_host"], int(mb["imap_port"]), timeout=25)
                if mb.get("use_ssl", 1)
                else imaplib.IMAP4(mb["imap_host"], int(mb["imap_port"]), timeout=25)
            )
            client.login(mb["imap_user"], pw)
            st, _ = client.select(mb["folder"] or "INBOX", readonly=True)
            if st != "OK":
                print(f"[{mb['label']}] ERROR selecting folder {mb['folder']}")
                continue

            last_uid = int(mb.get("last_uid") or 0)
            criteria = f"UID {last_uid + 1}:*" if (only_new and last_uid > 0) else "ALL"
            st, data = client.uid("search", None, criteria)
            if st != "OK" or not data or not data[0]:
                print(f"[{mb['label']}] 0 emails in {mb['folder']} (criteria: {criteria})")
                continue

            all_uids = sorted([int(u) for u in data[0].split() if u.isdigit()])
            if only_new and last_uid > 0:
                all_uids = [u for u in all_uids if u > last_uid]
            total_in_folder = len(all_uids)
            # Sample the most recent `max_emails`
            uids = all_uids[-max_emails:]
            print(f"\n[{mb['label']}] folder={mb['folder']} | total={total_in_folder} | checking latest={len(uids)}")

            mb_learned = mb_builtin = mb_miss = mb_skip = mb_big = mb_bytes = 0
            for uid in uids:
                if throttle_ms > 0:
                    time.sleep(throttle_ms / 1000.0)
                st_sz, sz_data = client.uid("fetch", str(uid), "(RFC822.SIZE)")
                size = 0
                if st_sz == "OK" and sz_data and sz_data[0]:
                    raw_meta = sz_data[0][0] if isinstance(sz_data[0], tuple) else sz_data[0]
                    size = _parse_size(raw_meta if isinstance(raw_meta, bytes) else b"")
                if size > max_size_kb * 1024:
                    mb_big += 1
                    grand_skipped_size += 1
                    continue

                st_msg, msg_data = client.uid("fetch", str(uid), "(BODY.PEEK[])")
                if st_msg != "OK" or not msg_data:
                    continue
                raw_bytes = None
                for part in msg_data:
                    if isinstance(part, tuple) and len(part) >= 2:
                        raw_bytes = part[1]
                        break
                if not raw_bytes:
                    continue
                mb_bytes += len(raw_bytes)
                total_bytes += len(raw_bytes)
                grand_scanned += 1

                msg = email.message_from_bytes(raw_bytes)
                sender = _decode_mime(msg.get("From"))
                subject = _decode_mime(msg.get("Subject"))
                body = extract_email_text(msg)
                clean_body = strip_html(body)[:5000]

                if not email_matches_filters(
                    subject, body, mb.get("subject_filter") or "", mb.get("body_filter") or "", mb.get("filter_match") or "any"
                ):
                    grand_filtered_out += 1
                    continue

                res = parse_email_regex(sender, subject, clean_body, default_currency=settings.default_currency, learned_rules=rules)
                body_tok = _estimate_tokens(f"{sender}\n{subject}\n{clean_body[:3500]}")

                if res.kind == "skip":
                    mb_skip += 1
                    grand_skipped_noise += 1
                elif res.parse_method == "learned_regex":
                    mb_learned += 1
                    grand_learned += 1
                    judge_in_tok += JUDGE_SYS_TOKENS + body_tok
                    judge_out_tok += JUDGE_OUT_TOKENS
                elif res.parse_method == "regex":
                    mb_builtin += 1
                    grand_builtin += 1
                    judge_in_tok += JUDGE_SYS_TOKENS + body_tok
                    judge_out_tok += JUDGE_OUT_TOKENS
                else:
                    mb_miss += 1
                    grand_misses += 1
                    miss_domains[_sender_domain(sender)] += 1
                    fallback_in_tok += FALLBACK_SYS_TOKENS + body_tok
                    fallback_out_tok += FALLBACK_OUT_TOKENS
                    synth_in_tok += SYNTH_SYS_TOKENS + body_tok
                    synth_out_tok += SYNTH_OUT_TOKENS

            mb_mb = mb_bytes / (1024 * 1024)
            print(
                f"  downloaded: {mb_mb:.2f} MB | learned_regex: {mb_learned} | builtin_regex: {mb_builtin} "
                f"| regex_miss (LLM): {mb_miss} | skipped(noise/otp): {mb_skip} | skipped(>{max_size_kb}KB): {mb_big}"
            )
        finally:
            if client is not None:
                try:
                    client.logout()
                except Exception:
                    pass

    db.close()

    total_mb = total_bytes / (1024 * 1024)
    print("\n" + "=" * 72)
    print("SUMMARY")
    print("=" * 72)
    print(f"IMAP downloaded : {total_mb:.2f} MB  ({(total_mb / 2500.0) * 100:.3f}% of Gmail ~2,500 MB/day limit)")
    print(f"Emails parsed   : {grand_scanned} scanned | {grand_filtered_out} filtered out | {grand_skipped_size} oversized skipped")
    print(f"  learned_regex : {grand_learned}  (0 fallback tokens)")
    print(f"  builtin_regex : {grand_builtin}  (0 fallback tokens)")
    print(f"  regex_miss    : {grand_misses}  (would trigger LLM fallback + regex synthesis)")
    print(f"  skipped/noise : {grand_skipped_noise}  (0 tokens)")

    if miss_domains:
        print("\nTop regex-miss sender domains (each unique template only needs 1 learned rule):")
        for dom, cnt in miss_domains.most_common(10):
            print(f"  {dom:<36} {cnt} email(s)")

    # Estimate Day-1 worst-case (every miss calls fallback + synthesis) + Week-1 Judge (100% of regex hits)
    n_regex = grand_learned + grand_builtin
    w1_in = fallback_in_tok + synth_in_tok + judge_in_tok
    w1_out = fallback_out_tok + synth_out_tok + judge_out_tok
    # After Week 1 (sampling at most judge_cap/day, assuming regex learns the distinct domains)
    avg_judge_in = (judge_in_tok // n_regex) if n_regex else 700
    avg_judge_out = JUDGE_OUT_TOKENS
    steady_judge_in = min(n_regex, judge_cap) * avg_judge_in
    steady_judge_out = min(n_regex, judge_cap) * avg_judge_out
    unique_templates = len(miss_domains)
    amortized_scale = (unique_templates / grand_misses) if grand_misses else 0.0
    best_in = int((fallback_in_tok + synth_in_tok) * amortized_scale)
    best_out = int((fallback_out_tok + synth_out_tok) * amortized_scale)

    print("\nTOKEN ESTIMATES")
    print(f"  LLM fallback (all misses)     : ~{fallback_in_tok:,} in / {fallback_out_tok:,} out")
    print(f"  Regex synthesis (all misses)  : ~{synth_in_tok:,} in / {synth_out_tok:,} out")
    print(f"  Week-1 Judge (100% regex hits): ~{judge_in_tok:,} in / {judge_out_tok:,} out")
    print(f"  Total First Run (worst case)  : ~{w1_in:,} in / {w1_out:,} out  ({w1_in + w1_out:,} total)")
    print(f"  Once learned ({unique_templates} templates)      : ~{best_in:,} in / {best_out:,} out + ~{steady_judge_in + steady_judge_out:,}/day judge cap ({judge_cap}/day)")

    print("\nESTIMATED USD COST (First-run worst case vs. Steady-state per day)")
    models_to_show = [active_model] + [m for m in MODEL_PRICING if m != active_model]
    for model in models_to_show:
        c_first = _cost_usd(w1_in, w1_out, model)
        c_day = _cost_usd(steady_judge_in, steady_judge_out, model)
        tag = "  <-- active" if model == active_model else ""
        print(f"  {model:<30} first=${c_first:.4f}   steady/day=${c_day:.4f}{tag}")

    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Zero-LLM-cost regex dry run & token estimator")
    ap.add_argument("--max-emails", type=int, default=100, help="Max recent emails per mailbox (default: 100)")
    ap.add_argument("--mailbox-id", type=int, default=None, help="Only check one mailbox ID")
    ap.add_argument("--max-size-kb", type=int, default=512, help="Skip emails larger than this KB (default: 512)")
    ap.add_argument("--throttle-ms", type=int, default=50, help="Delay between IMAP fetches in ms (default: 50)")
    ap.add_argument("--only-new", action="store_true", help="Only inspect UIDs > mailbox.last_uid")
    args = ap.parse_args()
    return run_dry_run(
        max_emails=args.max_emails,
        mailbox_id=args.mailbox_id,
        max_size_kb=args.max_size_kb,
        throttle_ms=args.throttle_ms,
        only_new=args.only_new,
    )


if __name__ == "__main__":
    raise SystemExit(main())
