from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path


def load_dotenv(path: Path | None = None) -> None:
    """Minimal .env file loader (no external dependencies)."""
    env_path = path or Path(os.environ.get("ENV_FILE", ".env"))
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        os.environ.setdefault(key, value)


def _env_bool(name: str, default: bool = False) -> bool:
    val = os.environ.get(name)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int) -> int:
    val = os.environ.get(name)
    if val is None or val.strip() == "":
        return default
    try:
        return int(val.strip())
    except ValueError:
        return default


@dataclass
class Settings:
    host: str
    port: int
    db_path: Path
    secret_key: str
    default_currency: str
    session_ttl_days: int
    cookie_secure: bool
    poll_interval_seconds: int
    daily_alert_hour: int
    reminder_check_interval_seconds: int
    enable_scheduler: bool
    openrouter_api_key: str
    openrouter_model: str
    openrouter_base_url: str
    openrouter_app_name: str
    ntfy_server_url: str
    telegram_bot_token: str
    seed_demo_if_empty: bool
    default_home_split_mode: str
    web_dir: Path
    email_start_date: str = "2026-12-01"

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv()
        project_root = Path(__file__).resolve().parent.parent
        data_dir = Path(os.environ.get("DATA_DIR", str(project_root / "data")))
        db_path = Path(os.environ.get("DB_PATH", str(data_dir / "hearthledger.db")))
        db_path.parent.mkdir(parents=True, exist_ok=True)

        # Persist a generated secret key alongside the DB so sessions survive restarts
        secret_key = os.environ.get("SECRET_KEY", "").strip()
        if not secret_key:
            secret_file = db_path.parent / ".secret_key"
            if secret_file.is_file():
                secret_key = secret_file.read_text(encoding="utf-8").strip()
            else:
                secret_key = secrets.token_hex(32)
                secret_file.write_text(secret_key, encoding="utf-8")
                try:
                    os.chmod(secret_file, 0o600)
                except OSError:
                    pass

        web_dir = Path(os.environ.get("WEB_DIR", str(project_root / "web")))

        return cls(
            host=os.environ.get("HOST", "0.0.0.0"),
            port=_env_int("PORT", 8080),
            db_path=db_path,
            secret_key=secret_key,
            default_currency=os.environ.get("DEFAULT_CURRENCY", "INR").upper(),
            session_ttl_days=_env_int("SESSION_TTL_DAYS", 30),
            cookie_secure=_env_bool("COOKIE_SECURE", False),
            poll_interval_seconds=_env_int("POLL_INTERVAL_SECONDS", 300),
            daily_alert_hour=_env_int("DAILY_ALERT_HOUR", 9),
            reminder_check_interval_seconds=_env_int("REMINDER_CHECK_INTERVAL_SECONDS", 1800),
            enable_scheduler=_env_bool("ENABLE_SCHEDULER", True),
            openrouter_base_url=(
                base_url := os.environ.get(
                    "OPENROUTER_BASE_URL", "http://llama-cpp:8080/v1"
                ).rstrip("/")
            ),
            openrouter_api_key=os.environ.get(
                "OPENROUTER_API_KEY",
                "" if "openrouter.ai" in base_url.lower() else "local",
            ).strip(),
            openrouter_model=os.environ.get(
                "OPENROUTER_MODEL", "NuExtract3"
            ).strip(),
            openrouter_app_name=os.environ.get("OPENROUTER_APP_NAME", "HearthLedger").strip(),
            ntfy_server_url=os.environ.get("NTFY_SERVER_URL", "https://ntfy.sh").rstrip("/"),
            telegram_bot_token=os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(),
            seed_demo_if_empty=_env_bool("SEED_DEMO_IF_EMPTY", False),
            default_home_split_mode=os.environ.get("DEFAULT_HOME_SPLIT_MODE", "joint_covered"),
            web_dir=web_dir,
            email_start_date=os.environ.get("EMAIL_START_DATE", "2026-12-01").strip(),
        )
