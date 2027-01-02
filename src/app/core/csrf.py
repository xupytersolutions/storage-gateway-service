from __future__ import annotations

import secrets

from app.config import settings
from app.core.errors import AppError

SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}


def secrets_match(left: str | None, right: str | None) -> bool:
    if not left or not right:
        return False
    return secrets.compare_digest(left, right)


def is_trusted_origin(origin: str | None, *, request_scheme: str, request_netloc: str) -> bool:
    if not origin:
        return True
    normalized = origin.rstrip("/")
    allowed = {item.rstrip("/") for item in settings.cors_origins}
    if normalized in allowed:
        return True
    return normalized == f"{request_scheme}://{request_netloc}"


def validate_admin_csrf(
    *,
    method: str,
    origin: str | None,
    request_scheme: str,
    request_netloc: str,
    csrf_cookie: str | None,
    csrf_header: str | None,
    session_csrf: str,
) -> None:
    if not settings.csrf_enabled or method.upper() in SAFE_METHODS:
        return
    if not is_trusted_origin(origin, request_scheme=request_scheme, request_netloc=request_netloc):
        raise AppError("CSRF_INVALID", message="Untrusted request origin")
    if not secrets_match(csrf_header, csrf_cookie) and not secrets_match(csrf_header, session_csrf):
        raise AppError("CSRF_INVALID")
