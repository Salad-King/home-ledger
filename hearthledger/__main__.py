from __future__ import annotations

import argparse
import json
import logging
import sys

from .billing import run_daily_bill_reminders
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
        choices=["serve", "seed", "sync-now", "check-bills"],
        help="Action to run (default: serve)",
    )
    parser.add_argument("--force", action="store_true", help="Force daily bill reminders or demo seeding")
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
        res = run_daily_bill_reminders(db, settings, force=args.force)
        print(json.dumps(res, indent=2))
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
