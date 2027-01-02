from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address

from app.config import settings
from app.core.error_registry import ERROR_REGISTRY


def _client_key(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return get_remote_address(request)


limiter = Limiter(
    key_func=_client_key,
    default_limits=[f"{settings.rate_limit_requests}/{settings.rate_limit_window_seconds}second"],
    enabled=settings.rate_limit_enabled,
    headers_enabled=True,
)


def rate_limit_exceeded_handler(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, RateLimitExceeded):
        raise exc
    spec = ERROR_REGISTRY["RATE_LIMITED"]
    request_id = getattr(request.state, "request_id", "")
    correlation_id = getattr(request.state, "correlation_id", "")
    content: dict[str, Any] = {
        "data": {
            "errors": [
                {
                    "code": "RATE_LIMITED",
                    "message": spec.message,
                    "field": None,
                }
            ]
        },
        "status": spec.status,
        "meta": {
            "requestId": request_id if isinstance(request_id, str) else "",
            "correlationId": correlation_id if isinstance(correlation_id, str) else "",
        },
    }
    retry_after = str(getattr(exc, "detail", "60") or "60")
    return JSONResponse(
        status_code=429,
        content=content,
        headers={"Retry-After": retry_after},
    )
