from __future__ import annotations

import logging
import threading

from .billing import match_all_pending_bills, run_daily_bill_reminders, run_monthly_cc_settlement_reminders
from .bookkeeping import check_budget_alerts
from .config import Settings
from .db import Database
from .imap_sync import sync_all_mailboxes
from .indmoney import refresh_all_market_prices

logger = logging.getLogger(__name__)
MARKET_REFRESH_INTERVAL_SECONDS = 3600


class BackgroundScheduler:
    """Simple daemon threads for IMAP polling, bill/budget reminders, and hourly market price updates."""

    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        if not self.settings.enable_scheduler:
            return
        t_mail = threading.Thread(target=self._mail_loop, name="imap-poller", daemon=True)
        t_bills = threading.Thread(target=self._bill_loop, name="bill-reminders", daemon=True)
        t_market = threading.Thread(target=self._market_loop, name="market-prices", daemon=True)
        self._threads = [t_mail, t_bills, t_market]
        for t in self._threads:
            t.start()

    def stop(self) -> None:
        self._stop.set()

    def _mail_loop(self) -> None:
        interval = max(30, self.settings.poll_interval_seconds)
        # Small initial delay so server starts immediately
        if self._stop.wait(5):
            return
        while not self._stop.is_set():
            try:
                sync_all_mailboxes(self.db, self.settings)
            except Exception as exc:
                logger.warning("Scheduled mailbox sync error: %s", exc)
            if self._stop.wait(interval):
                break

    def _bill_loop(self) -> None:
        interval = max(60, self.settings.reminder_check_interval_seconds)
        if self._stop.wait(3):
            return
        while not self._stop.is_set():
            try:
                match_all_pending_bills(self.db, self.settings)
                run_daily_bill_reminders(self.db, self.settings, force=False)
                run_monthly_cc_settlement_reminders(self.db, self.settings, force=False)
                check_budget_alerts(self.db, self.settings)
            except Exception as exc:
                logger.warning("Scheduled bill reminder error: %s", exc)
            if self._stop.wait(interval):
                break

    def _market_loop(self) -> None:
        if self._stop.wait(30):
            return
        while not self._stop.is_set():
            try:
                refresh_all_market_prices(self.db, self.settings.default_currency)
            except Exception as exc:
                logger.warning("Scheduled market price refresh error: %s", exc)
            if self._stop.wait(MARKET_REFRESH_INTERVAL_SECONDS):
                break
