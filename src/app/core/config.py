from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "Storage Gateway Service"
    app_env: str = "development"
    host: str = "0.0.0.0"
    port: int = 8011
    log_level: str = "INFO"
    api_prefix: str = "/api/v1"
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:3000"])
    database_url: str = "postgresql+asyncpg://postgres:postgres@xupyter-db:5432/storage_gateway"
    max_page_size: int = 100
    default_page_size: int = 20
    bootstrap_token: str = ""
    admin_session_ttl_seconds: int = 28800
    admin_cookie_secure: bool = False
    password_iterations: int = Field(default=600_000, ge=10_000)
    api_key_prefix: str = Field(default="sgk", pattern=r"^[a-z0-9]+$")
    ready_timeout_seconds: float = Field(default=2.0, gt=0, le=30)
    encryption_secret: str = Field(
        default="dev-only-change-me-32-characters-minimum", min_length=32
    )
    max_upload_size_mb: int = Field(default=100, ge=1)
    cdn_base_url: str = ""
    signed_url_ttl_seconds: int = Field(default=3600, ge=60)
    default_auto_switch: bool = True
    max_retention_days: int = Field(default=3650, ge=1)
    max_idle_days: int = Field(default=365, ge=1)
    last_access_touch_seconds: int = Field(default=300, ge=0)
    cleanup_batch_size: int = Field(default=100, ge=1, le=1000)
    cleanup_interval_seconds: int = Field(default=60, ge=5)
    http_client_timeout_seconds: float = Field(default=10.0, gt=0, le=120)


settings = Settings()
