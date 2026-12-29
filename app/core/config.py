"""Application configuration via pydantic-settings. All defaults are safe for local dev."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Core
    app_env: str = "development"
    database_url: str = "sqlite+aiosqlite:///./wfp_snd_dev.db"
    cors_origins: str = "http://localhost:8081"
    report_timezone: str = "Africa/Nairobi"

    # Secrets
    device_jwt_secret: str = "dev-device-secret-change-me"
    admin_jwt_secret: str = "dev-admin-secret-change-me"
    sync_ack_secret: str = "dev-ack-secret-change-me"
    msisdn_hash_salt: str = "dev-msisdn-salt"

    # Bootstrap admin
    initial_admin_email: str = "admin@example.org"
    initial_admin_password: str = ""

    # USB fallback bundles (Phase 3 pipeline; empty disables decryption route)
    usb_export_aes_key: str = ""

    # Optional adapters - feature flagged OFF by default
    enable_posthog_s2s: bool = False
    posthog_api_key: str = ""
    posthog_host: str = "https://eu.i.posthog.com"

    sync_rate_limit_per_minute: int = 30

    # Module asset storage — VPS local disk behind the API (WFP-EP-1).
    # Relative paths resolve against the process working directory; the
    # directory is created lazily at first write and must persist across
    # deploys (never point it at /tmp or an ephemeral container layer).
    asset_storage_dir: str = "var/assets"
    # Hard cap on a single asset upload; bytes past this are 413'd.
    asset_upload_max_bytes: int = 200 * 1024 * 1024  # 200 MiB

    @property
    def async_database_url(self) -> str:
        """Normalise the Neon/libpq URL into the asyncpg (or aiosqlite) driver form.

        asyncpg does not accept libpq's `sslmode`/`channel_binding` connect kwargs,
        so they are stripped here; TLS is attached as a verified SSL context in
        app.core.db when the original URL asked for it (asyncpg negotiates SCRAM
        channel binding automatically over TLS).
        """
        url = self.database_url
        if url.startswith("postgresql://"):
            url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
        elif url.startswith("postgres://"):
            url = url.replace("postgres://", "postgresql+asyncpg://", 1)
        return url

    @property
    def database_ssl_required(self) -> bool:
        """True when the raw DATABASE_URL requests TLS (sslmode/ssl param)."""
        return "sslmode=require" in self.database_url or "ssl=require" in self.database_url

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
