from __future__ import annotations

import logging
import threading
from collections import deque
from datetime import datetime, timezone
from typing import Any

DEFAULT_LOG_BUFFER_SIZE = 500


class RingBufferLogHandler(logging.Handler):
    """Thread-safe in-memory ring buffer storing the most recent formatted log entries."""

    def __init__(self, maxlen: int = DEFAULT_LOG_BUFFER_SIZE) -> None:
        super().__init__(level=logging.INFO)
        self.maxlen = max(1, int(maxlen))
        self._lock = threading.Lock()
        self._entries: deque[dict[str, str]] = deque(maxlen=self.maxlen)
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = self.format(record)
            entry = {
                "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(timespec="seconds"),
                "level": record.levelname,
                "logger": record.name,
                "message": record.getMessage(),
                "line": line,
            }
            with self._lock:
                self._entries.append(entry)
        except Exception:
            self.handleError(record)

    def get_entries(self, limit: int = DEFAULT_LOG_BUFFER_SIZE, level: str = "", query: str = "") -> tuple[list[dict[str, str]], int]:
        lim = max(1, min(self.maxlen, int(limit or self.maxlen)))
        lvl = (level or "").strip().upper()
        q = (query or "").strip().lower()
        with self._lock:
            snapshot = list(self._entries)
        total = len(snapshot)
        if lvl and lvl != "ALL":
            snapshot = [e for e in snapshot if e["level"] == lvl]
        if q:
            snapshot = [e for e in snapshot if q in e["line"].lower()]
        return snapshot[-lim:], total


_GLOBAL_HANDLER: RingBufferLogHandler | None = None
_INSTALL_LOCK = threading.Lock()


def install_log_buffer(maxlen: int = DEFAULT_LOG_BUFFER_SIZE) -> RingBufferLogHandler:
    """Ensure a single RingBufferLogHandler is attached to the root logger."""
    global _GLOBAL_HANDLER
    with _INSTALL_LOCK:
        if _GLOBAL_HANDLER is None:
            _GLOBAL_HANDLER = RingBufferLogHandler(maxlen=maxlen)
        root = logging.getLogger()
        if _GLOBAL_HANDLER not in root.handlers:
            root.addHandler(_GLOBAL_HANDLER)
        return _GLOBAL_HANDLER


def get_recent_logs(limit: int = DEFAULT_LOG_BUFFER_SIZE, level: str = "", query: str = "") -> dict[str, Any]:
    handler = install_log_buffer()
    entries, total = handler.get_entries(limit=limit, level=level, query=query)
    return {
        "entries": entries,
        "lines": [e["line"] for e in entries],
        "count": len(entries),
        "total_buffered": total,
        "capacity": handler.maxlen,
    }
