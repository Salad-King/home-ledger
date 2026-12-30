from __future__ import annotations

import json
import logging
import urllib.error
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
                logger.info("alert_delivery channel=ntfy user=%s status=%s title=%r", user_row.get("username"), resp.status, title)
                if 200 <= resp.status < 300:
                    any_ok = True
        except Exception as exc:
            logger.warning("alert_delivery channel=ntfy user=%s failed error=%s title=%r", user_row.get("username"), exc, title)

    tg_chat_id = (user_row.get("telegram_chat_id") or "").strip()
    if tg_chat_id and settings.telegram_bot_token:
        attempted = True
        try:
            url = f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage"
            payload = {
                "chat_id": tg_chat_id,
                "text": f"{title}\n{message}",
            }
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                method="POST",
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                logger.info("alert_delivery channel=telegram user=%s status=%s title=%r", user_row.get("username"), resp.status, title)
                if 200 <= resp.status < 300:
                    any_ok = True
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")[:300]
            logger.warning("alert_delivery channel=telegram user=%s failed status=%s body=%s title=%r", user_row.get("username"), exc.code, err_body, title)
        except Exception as exc:
            logger.warning("alert_delivery channel=telegram user=%s failed error=%s title=%r", user_row.get("username"), exc, title)
    elif tg_chat_id and not settings.telegram_bot_token:
        logger.warning("alert_delivery channel=telegram user=%s skipped reason=missing_TELEGRAM_BOT_TOKEN title=%r", user_row.get("username"), title)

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
                logger.info("alert_delivery channel=webhook user=%s status=%s title=%r", user_row.get("username"), resp.status, title)
                if 200 <= resp.status < 300:
                    any_ok = True
        except Exception as exc:
            logger.warning("alert_delivery channel=webhook user=%s failed error=%s title=%r", user_row.get("username"), exc, title)

    if not attempted:
        logger.info("alert_delivery channel=in_app_only user=%s reason=no_push_channel_configured title=%r", user_row.get("username"), title)
        return "in_app"
    return "sent" if any_ok else "failed"
