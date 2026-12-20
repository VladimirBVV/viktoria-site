"""Налаштування з .env / змінних оточення."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def _ids(name: str) -> set[int]:
    raw = os.getenv(name, "")
    return {int(x) for x in raw.replace(";", ",").split(",") if x.strip().lstrip("-").isdigit()}


def _bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    return default if v is None else v.strip().lower() in ("1", "true", "yes", "так", "on")


@dataclass
class Config:
    bot_token: str
    admin_ids: set[int] = field(default_factory=set)
    allowed_user_ids: set[int] = field(default_factory=set)
    database_url: str = "sqlite+aiosqlite:///storage/bot.db"
    timezone: str = "Europe/Kyiv"
    domria_enabled: bool = True
    domria_api_key: str | None = None
    domria_interval_min: int = 10
    olx_enabled: bool = True
    olx_interval_min: int = 10
    olx_pages: int = 2
    rieltor_enabled: bool = False
    rieltor_interval_min: int = 20
    lun_enabled: bool = True
    lun_interval_min: int = 60
    backfill_days: int = 7
    olx_backfill_pages: int = 10
    seller_ads_threshold: int = 3
    alert_after_min: int = 30

    @classmethod
    def load(cls) -> "Config":
        _load_dotenv(Path(__file__).parent / ".env")
        token = os.getenv("BOT_TOKEN", "")
        if not token:
            raise SystemExit("BOT_TOKEN не задано. Скопіюйте .env.example у .env і впишіть токен від @BotFather.")
        return cls(
            bot_token=token,
            admin_ids=_ids("ADMIN_IDS"),
            allowed_user_ids=_ids("ALLOWED_USER_IDS"),
            database_url=os.getenv("DATABASE_URL", cls.database_url),
            timezone=os.getenv("TZ_NAME", cls.timezone),
            domria_enabled=_bool("DOMRIA_ENABLED", True),
            domria_api_key=os.getenv("DOMRIA_API_KEY") or None,
            domria_interval_min=int(os.getenv("DOMRIA_INTERVAL_MIN", cls.domria_interval_min)),
            olx_enabled=_bool("OLX_ENABLED", True),
            olx_interval_min=int(os.getenv("OLX_INTERVAL_MIN", cls.olx_interval_min)),
            olx_pages=int(os.getenv("OLX_PAGES", cls.olx_pages)),
            rieltor_enabled=_bool("RIELTOR_ENABLED", False),
            rieltor_interval_min=int(os.getenv("RIELTOR_INTERVAL_MIN", cls.rieltor_interval_min)),
            lun_enabled=_bool("LUN_ENABLED", True),
            lun_interval_min=int(os.getenv("LUN_INTERVAL_MIN", cls.lun_interval_min)),
            backfill_days=int(os.getenv("BACKFILL_DAYS", cls.backfill_days)),
            olx_backfill_pages=int(os.getenv("OLX_BACKFILL_PAGES", cls.olx_backfill_pages)),
            seller_ads_threshold=int(os.getenv("SELLER_ADS_THRESHOLD", cls.seller_ads_threshold)),
            alert_after_min=int(os.getenv("ALERT_AFTER_MIN", cls.alert_after_min)),
        )
