import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any, cast

from app.config import settings

request_id_ctx: ContextVar[str | None] = ContextVar("request_id", default=None)
correlation_id_ctx: ContextVar[str | None] = ContextVar("correlation_id", default=None)
user_id_ctx: ContextVar[str | None] = ContextVar("user_id", default=None)
tenant_id_ctx: ContextVar[str | None] = ContextVar("tenant_id", default=None)
application_id_ctx: ContextVar[str | None] = ContextVar("application_id", default=None)
api_key_id_ctx: ContextVar[str | None] = ContextVar("api_key_id", default=None)

SENSITIVE_KEYS = {
    "password",
    "secret",
    "token",
    "authorization",
    "cookie",
    "api_key",
    "apikey",
    "csrf",
    "bootstrap_token",
    "encryption_secret",
    "access_key",
    "secret_key",
    "session",
}
SENSITIVE_PATTERN = re.compile(
    r"(?i)\b(password|secret|token|authorization|cookie|api_key|apikey|csrf|access_key|secret_key)"
    r"\s*[=:]\s*('[^']*'|\"[^\"]*\"|[^\s,;]+)"
)
BEARER_PATTERN = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]+")


def redact(value: object) -> object:
    if isinstance(value, dict):
        value_dict = cast(dict[object, object], value)
        redacted: dict[str, object] = {}
        for raw_key, raw_value in value_dict.items():
            key = str(raw_key)
            if any(part in key.lower() for part in SENSITIVE_KEYS):
                redacted[key] = "[REDACTED]"
            else:
                redacted[key] = redact(raw_value)
        return redacted
    if isinstance(value, list):
        value_list = cast(list[object], value)
        return [redact(item) for item in value_list]
    if isinstance(value, tuple):
        value_tuple = cast(tuple[object, ...], value)
        return [redact(item) for item in value_tuple]
    if isinstance(value, str):
        sanitized = BEARER_PATTERN.sub(r"\1 [REDACTED]", value)
        return SENSITIVE_PATTERN.sub(r"\1=[REDACTED]", sanitized)
    return value


def sanitize_message(message: str) -> str:
    sanitized = BEARER_PATTERN.sub(r"\1 [REDACTED]", message)
    return SENSITIVE_PATTERN.sub(r"\1=[REDACTED]", sanitized)


def _context() -> dict[str, str | None]:
    return {
        "request_id": request_id_ctx.get(),
        "correlation_id": correlation_id_ctx.get(),
        "user_id": user_id_ctx.get(),
        "tenant_id": tenant_id_ctx.get(),
        "application_id": application_id_ctx.get(),
        "api_key_id": api_key_id_ctx.get(),
    }


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": sanitize_message(record.getMessage()),
            "service": settings.app_name,
        }
        for key, value in _context().items():
            if value is not None:
                payload[key] = value
        extra = getattr(record, "extra_fields", None)
        if isinstance(extra, dict):
            redacted = redact(cast(dict[object, object], extra))
            if isinstance(redacted, dict):
                payload.update(cast(dict[str, object], redacted))
        if record.exc_info:
            payload["exception"] = sanitize_message(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=True, default=str)


class ContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        for key, value in _context().items():
            if getattr(record, key, None) is None and value is not None:
                setattr(record, key, value)
        return True


def configure_logging() -> None:
    root = logging.getLogger()
    root.handlers.clear()
    if not settings.log_enabled:
        root.setLevel(logging.CRITICAL)
        root.addHandler(logging.NullHandler())
        return
    root.setLevel(settings.log_level.upper())
    handler: logging.Handler = logging.StreamHandler(sys.stdout)
    if settings.log_format.lower() == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(
            logging.Formatter(
                "%(asctime)s %(levelname)s %(name)s %(message)s "
                "request_id=%(request_id)s correlation_id=%(correlation_id)s "
                "user_id=%(user_id)s tenant_id=%(tenant_id)s"
            )
        )
    handler.addFilter(ContextFilter())
    root.addHandler(handler)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uv_logger = logging.getLogger(name)
        uv_logger.handlers.clear()
        uv_logger.propagate = True


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)


logger = get_logger("storage-gateway")
