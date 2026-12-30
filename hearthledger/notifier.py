from __future__ import annotations

import json
import logging
import urllib.request
from typing import Any

from .config import Settings

logger = logging.getLogger(__name__)


def deliver_user_alert(
    user_row: dict[str, Any],
    title: str,
    message: str,
    settings: Settings,
    priority: str = "high",
) -> str:
    """Deliver alert strictly to the target user's configured push channels.

    Returns a delivery status string: 'in_app', 'sent', or 'failed'.
    """
    attempted = False
    any_ok = False

    ntfy_topic = (user_row.get("ntfy_topic") or "").strip()
    if ntfy_topic:
        attempted = True
        try:
            url = f"{settings.ntfy_server_url}/{ntfy_topic}"
            req = urllib.request.Request(
                url,
                data=message.encode("utf-8"),
                method="POST",
                headers={
                    "Title": title,
                    "Priority": priority,
                    "Tags": "money_with_wings,bell",
                },
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                if 200 <= resp.status < 300:
                    any_ok = True
        except Exception as exc:
            logger.warning("ntfy alert failed for user %s: %s", user_row.get("username"), exc)

    tg_chat_id = (user_row.get("telegram_chat_id") or "").strip()
    if tg_chat_id and settings.telegram_bot_token:
        attempted = True
        try:
            url = f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage"
            payload = {
                "chat_id": tg_chat_id,
                "text": f"*{title}*\n{message}",
                "parse_mode": "Markdown",
            }
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                method="POST",
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                if 200 <= resp.status < 300:
                    any_ok = True
        except Exception as exc:
            logger.warning("Telegram alert failed for user %s: %s", user_row.get("username"), exc)

    webhook_url = (user_row.get("webhook_url") or "").strip()
    if webhook_url:
        attempted = True
        try:
            payload = {
                "user": user_row.get("username"),
                "title": title,
                "message": message,
                "priority": priority,
            }
            req = urllib.request.Request(
                webhook_url,
                data=json.dumps(payload).encode("utf-8"),
                method="POST",
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                if 200 <= resp.status < 300:
                    any_ok = True
        except Exception as exc:
            logger.warning("Webhook alert failed for user %s: %s", user_row.get("username"), exc)

    if not attempted:
        return "in_app"
    return "sent" if any_ok else "failed"
