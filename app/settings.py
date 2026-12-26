from typing import Optional
from pydantic import SecretStr, AnyUrl
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    TOKEN: SecretStr
    TELEGRAM_SECRET: SecretStr

    STATISTICS_HEARTBEAT_URL: AnyUrl

    UPTIME_API_TOKEN: SecretStr
    UPTIME_MONITOR_ID: SecretStr

    NGROK_AUTHTOKEN: SecretStr = SecretStr("")
    UKRAINEALARM_TOKEN: SecretStr

    ADMINS_CHAT_ID: int = 1568892912
    ADMINS_MODERATION_THREAD_ID: Optional[int]
    ADMINS_BUGS_THREAD_ID: Optional[int]
    ADMINS_FEEDBACK_THREAD_ID: Optional[int]
    ADMINS_STREAM_THREAD_ID: Optional[int]
    ADMINS: Optional[list[int]] = None

    # Own domain (e.g. "bot.example.com" or "https://bot.example.com") that is
    # forwarded to this app by a reverse proxy such as Caddy. If set, ngrok is
    # not used at all.
    DOMAIN: Optional[str] = None

    BASE_URL: AnyUrl = AnyUrl("http://localhost:8000")

    @property
    def DOMAIN_URL(self) -> Optional[str]:
        domain = (self.DOMAIN or "").strip().rstrip("/")
        if not domain:
            return None
        if "://" not in domain:
            domain = f"https://{domain}"
        return domain

    SPOTIPY_CLIENT_ID: SecretStr
    SPOTIPY_CLIENT_SECRET: SecretStr

    COOKIES_PATH: Optional[str] = None

    # The statistics website, e.g. "https://stats.example.com". Personal pages
    # and the website's listener data work only when both are set.
    WEBSITE_URL: Optional[str] = None
    # Shared with the website: protects /listeners and signs personal links.
    # Generate with: python -c "import secrets; print(secrets.token_urlsafe(32))"
    WEBSITE_SECRET: SecretStr = SecretStr("")

    @property
    def WEBHOOK_URL(self) -> str:
        return f"{self.BASE_URL}webhook"

    model_config = SettingsConfigDict(env_file=("stack.env", ".env"), extra="ignore")


settings = Settings()
