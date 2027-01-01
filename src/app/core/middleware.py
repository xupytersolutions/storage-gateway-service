import time
import uuid
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response

from app.core.constants import (
    CORRELATION_ID_HEADER,
    MAX_REQUEST_ID_LENGTH,
    REQUEST_ID_HEADER,
)
from app.core.logging import (
    api_key_id_ctx,
    application_id_ctx,
    correlation_id_ctx,
    logger,
    request_id_ctx,
    tenant_id_ctx,
    user_id_ctx,
)


def _header_value(request: Request, name: str) -> str | None:
    incoming = request.headers.get(name, "").strip()
    if 0 < len(incoming) <= MAX_REQUEST_ID_LENGTH:
        return incoming
    return None


def _resolve_request_id(request: Request) -> str:
    return _header_value(request, REQUEST_ID_HEADER) or uuid.uuid4().hex


def _resolve_correlation_id(request: Request) -> str:
    return _header_value(request, CORRELATION_ID_HEADER) or _resolve_request_id(request)


def _safe_path(request: Request) -> str:
    path = request.url.path
    if path.startswith("/api/v1/uploads/"):
        return "/api/v1/uploads/{token}"
    if path.startswith("/uploads/"):
        return "/uploads/{token}"
    return path


def register_middleware(app: FastAPI) -> None:
    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request_id = _resolve_request_id(request)
        correlation_id = _resolve_correlation_id(request)
        request.state.request_id = request_id
        request.state.correlation_id = correlation_id
        tokens = [
            request_id_ctx.set(request_id),
            correlation_id_ctx.set(correlation_id),
            user_id_ctx.set(None),
            tenant_id_ctx.set(None),
            application_id_ctx.set(None),
            api_key_id_ctx.set(None),
        ]
        started = time.perf_counter()
        is_probe = request.url.path in {"/health", "/ready"}
        log = logger.debug if is_probe else logger.info
        try:
            log(
                "request started",
                extra={
                    "extra_fields": {
                        "event": "http_request_started",
                        "method": request.method,
                        "path": _safe_path(request),
                    }
                },
            )
            response = await call_next(request)
        except Exception:
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            logger.exception(
                "request failed",
                extra={
                    "extra_fields": {
                        "event": "http_request_failed",
                        "method": request.method,
                        "path": _safe_path(request),
                        "duration_ms": duration_ms,
                    }
                },
            )
            raise
        else:
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            response.headers[REQUEST_ID_HEADER] = request_id
            response.headers[CORRELATION_ID_HEADER] = correlation_id
            log(
                "request completed",
                extra={
                    "extra_fields": {
                        "event": "http_request_completed",
                        "method": request.method,
                        "path": _safe_path(request),
                        "status_code": int(response.status_code),
                        "duration_ms": duration_ms,
                    }
                },
            )
            return response
        finally:
            request_id_ctx.reset(tokens[0])
            correlation_id_ctx.reset(tokens[1])
            user_id_ctx.reset(tokens[2])
            tenant_id_ctx.reset(tokens[3])
            application_id_ctx.reset(tokens[4])
            api_key_id_ctx.reset(tokens[5])
