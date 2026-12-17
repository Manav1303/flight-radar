import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return int(raw.strip())


@dataclass(frozen=True)
class Settings:
    app_name: str = os.getenv("APP_NAME", "Flight Radar")
    app_env: str = os.getenv("APP_ENV", "development")
    log_level: str = os.getenv("LOG_LEVEL", "INFO")

    telegram_bot_token: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    telegram_chat_id: str = os.getenv("TELEGRAM_CHAT_ID", "")

    supabase_url: str = os.getenv("SUPABASE_URL", "")
    supabase_service_role_key: str = os.getenv(
        "SUPABASE_SERVICE_ROLE_KEY", ""
    )

    amadeus_api_key: str = os.getenv("AMADEUS_API_KEY", "")
    amadeus_api_secret: str = os.getenv("AMADEUS_API_SECRET", "")
    amadeus_env: str = os.getenv("AMADEUS_ENV", "test")
    duffel_api_token: str = os.getenv("DUFFEL_API_TOKEN", "")
    ignav_api_key: str = os.getenv("IGNAV_API_KEY", "")
    ignav_base_url: str = os.getenv("IGNAV_BASE_URL", "")

    enable_live_providers: bool = _env_bool("ENABLE_LIVE_PROVIDERS", False)
    enable_live_alerts: bool = _env_bool("ENABLE_LIVE_ALERTS", False)
    max_searches_per_scan: int = _env_int("MAX_SEARCHES_PER_SCAN", 10)
    stale_scan_timeout_minutes: int = _env_int("STALE_SCAN_TIMEOUT_MINUTES", 30)
    ignav_monthly_limit: int = _env_int("IGNAV_MONTHLY_LIMIT", 1000)
    amadeus_monthly_limit: int = _env_int("AMADEUS_MONTHLY_LIMIT", 2000)
    estimated_cost_per_search: str = os.getenv("ESTIMATED_COST_PER_SEARCH", "0")


settings = Settings()
