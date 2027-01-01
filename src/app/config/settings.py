from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = Field(default="Storage Gateway Service", min_length=1)
    app_env: Literal["development", "staging", "production", "test"] = Field(default="development")
    host: str = Field(default="0.0.0.0", min_length=1)
    port: int = Field(default=8011, ge=1, le=65535)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(default="INFO")
    log_enabled: bool = Field(default=True)
    log_format: Literal["json", "text"] = Field(default="json")
    log_destination: Literal["stdout"] = Field(default="stdout")
    log_max_bytes: int = Field(default=10_485_760, gt=0)
    log_request_body: bool = Field(default=False)
    log_response_body: bool = Field(default=False)
    log_max_body_bytes: int = Field(default=2048, gt=0)
    api_prefix: str = Field(default="/api/v1", min_length=1)

    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:3000"])
    rate_limit_enabled: bool = Field(default=True)
    rate_limit_requests: int = Field(default=120, ge=1)
    rate_limit_window_seconds: int = Field(default=60, ge=1)
    csrf_enabled: bool = Field(default=True)

    database_url: str = Field(..., min_length=1)

    max_page_size: int = Field(default=100, ge=1, le=500)
    default_page_size: int = Field(default=20, ge=1)

    bootstrap_token: str = Field(default="")
    admin_session_ttl_seconds: int = Field(default=28800, ge=300)
    admin_cookie_secure: bool = Field(default=False)

    password_iterations: int = Field(default=600_000, ge=100_000)
    api_key_prefix: str = Field(default="sgk", min_length=2, max_length=16, pattern=r"^[a-z0-9]+$")
    ready_timeout_seconds: float = Field(default=2.0, gt=0, le=30)

    encryption_secret: str = Field(min_length=32)

    max_upload_size_mb: int = Field(default=100, ge=1, le=10_240)
    cdn_base_url: str = Field(default="")
    signed_url_ttl_seconds: int = Field(default=3600, ge=60, le=604_800)
    default_auto_switch: bool = Field(default=True)

    upload_url_default_ttl_seconds: int = Field(default=900, ge=60, le=604_800)
    upload_url_max_ttl_seconds: int = Field(default=86_400, ge=60, le=604_800)
    upload_url_lease_seconds: int = Field(default=300, ge=30, le=3600)
    upload_url_max_content_types: int = Field(default=20, ge=1, le=100)

    max_retention_days: int = Field(default=3650, ge=1)
    max_idle_days: int = Field(default=365, ge=1)
    last_access_touch_seconds: int = Field(default=300, ge=0)

    cleanup_batch_size: int = Field(default=100, ge=1, le=1000)
    cleanup_interval_seconds: int = Field(default=60, ge=5)

    http_client_timeout_seconds: float = Field(default=10.0, gt=0, le=120)

    @field_validator("log_level", "log_format", mode="before")
    @classmethod
    def normalize_log_fields(cls, value: object) -> object:
        if isinstance(value, str):
            normalized = value.strip()
            if normalized.upper() in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
                return normalized.upper()
            return normalized.lower()
        return value

    @field_validator("api_prefix")
    @classmethod
    def validate_api_prefix(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized.startswith("/"):
            raise ValueError("api_prefix must start with '/'")
        return normalized.rstrip("/") or "/"

    @field_validator("cors_origins", mode="before")
    @classmethod
    def parse_cors_origins(cls, value: object) -> object:
        if isinstance(value, str):
            raw = value.strip()
            if not raw:
                return []
            if raw.startswith("["):
                return value
            return [item.strip() for item in raw.split(",") if item.strip()]
        return value

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized.startswith(("postgresql+asyncpg://", "postgresql://")):
            raise ValueError("database_url must be a PostgreSQL DSN")
        return normalized

    @field_validator("cdn_base_url")
    @classmethod
    def validate_cdn_base_url(cls, value: str) -> str:
        normalized = value.strip().rstrip("/")
        if normalized and not normalized.startswith(("http://", "https://")):
            raise ValueError("cdn_base_url must start with http:// or https://")
        return normalized

    @model_validator(mode="after")
    def validate_pagination(self) -> "Settings":
        if self.default_page_size > self.max_page_size:
            raise ValueError("default_page_size must be <= max_page_size")
        return self

    @model_validator(mode="after")
    def validate_upload_url(self) -> "Settings":
        if self.upload_url_default_ttl_seconds > self.upload_url_max_ttl_seconds:
            raise ValueError("upload_url_default_ttl_seconds must be <= upload_url_max_ttl_seconds")
        return self

    @model_validator(mode="after")
    def validate_production(self) -> "Settings":
        if self.app_env == "production":
            if not self.admin_cookie_secure:
                raise ValueError("admin_cookie_secure must be true in production")
            if self.encryption_secret == "dev-only-change-me-32-characters-minimum":
                raise ValueError("encryption_secret must be set in production")
        return self


settings = Settings()  # type: ignore[call-arg]
