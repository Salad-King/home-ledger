from __future__ import annotations

import argparse
import json
import logging
import sys

from .billing import run_daily_bill_reminders, run_monthly_cc_settlement_reminders
from .config import Settings
from .db import Database
from .demo import seed_demo_data
from .imap_sync import sync_all_mailboxes
from .scheduler import BackgroundScheduler
from .server import create_server


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    parser = argparse.ArgumentParser(description="HearthLedger — Email-first family expense & bill tracker")
    parser.add_argument(
        "command",
        nargs="?",
        default="serve",
        choices=["serve", "seed", "sync-now", "check-bills", "reset-index", "import-timeline", "seed-templates"],
        help="Action to run (default: serve)",
    )
    parser.add_argument("--force", action="store_true", help="Force daily bill reminders or demo seeding")
    parser.add_argument("--user", dest="username", default="", help="Username for import-timeline")
    parser.add_argument("--file", dest="timeline_file", default="", help="Path to Timeline.json for import-timeline")
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    db = Database(settings.db_path)

    if args.command == "seed":
        res = seed_demo_data(db, settings, force=args.force)
        print(json.dumps({"ok": True, "seeded": res}, indent=2))
        return 0

    if args.command == "sync-now":
        res = sync_all_mailboxes(db, settings)
        print(json.dumps(res, indent=2))
        return 0

    if args.command == "check-bills":
        res = {
            "bills": run_daily_bill_reminders(db, settings, force=args.force),
            "cc_settlement": run_monthly_cc_settlement_reminders(db, settings, force=args.force),
        }
        print(json.dumps(res, indent=2))
        return 0

    if args.command == "reset-index":
        from datetime import date

        with db.write() as conn:
            conn.execute("DELETE FROM bill_payments")
            conn.execute("DELETE FROM alerts")
            conn.execute("DELETE FROM bills")
            conn.execute("DELETE FROM transactions")
            conn.execute("DELETE FROM email_logs")
            conn.execute("UPDATE mailboxes SET last_uid = 0, last_synced_at = NULL, last_error = ''")
            conn.execute(
                "INSERT INTO app_settings(key, value) VALUES('judge_started_at', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (date.today().isoformat(),),
            )
        print(json.dumps({"ok": True, "email_start_date": settings.email_start_date, "note": "Cleared transactions, bills, alerts, email_logs, and reset last_uid=0. Kept users, accounts, mailboxes, regex_rules, and openrouter_model."}))
        return 0

    if args.command == "import-timeline":
        from pathlib import Path
        from .timeline import import_timeline_data

        if not args.username or not args.timeline_file:
            print("Usage: python -m hearthledger import-timeline --user <username> --file <Timeline.json>", file=sys.stderr)
            return 2
        with db.read() as conn:
            u = conn.execute("SELECT id FROM users WHERE username = ?", (args.username.strip().lower(),)).fetchone()
        if not u:
            print(f"User not found: {args.username}", file=sys.stderr)
            return 1
        data = json.loads(Path(args.timeline_file).read_text(encoding="utf-8"))
        res = import_timeline_data(db, int(u["id"]), data, correlate=True, start_date_cutoff=settings.email_start_date)
        print(json.dumps(res, indent=2))
        return 0

    if args.command == "seed-templates":
        from .templates import seed_templates_from_logs

        res = seed_templates_from_logs(db)
        print(json.dumps({"ok": True, **res}, indent=2))
        return 0

    if settings.seed_demo_if_empty:
        seeded = seed_demo_data(db, settings, force=False)
        if seeded["users"]:
            logging.info("Seeded demo data (logins: user1/demo1234, user2/demo1234)")

    scheduler = BackgroundScheduler(db, settings)
    scheduler.start()
    server = create_server(db, settings)
    logging.info("HearthLedger listening on http://%s:%s", settings.host, settings.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        scheduler.stop()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
