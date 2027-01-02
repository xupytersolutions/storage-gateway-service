from __future__ import annotations

import time
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response

from app.core.constants import MAX_REQUEST_ID_LENGTH
from app.core.logging import logger
from app.db.models import ApiRequestLog
from app.db.session import SessionLocal
from app.shared.ids import new_id

SKIP_PATHS = {"/", "/health", "/ready", "/docs", "/redoc", "/openapi.json"}
MAX_METHOD_LENGTH = 10
MAX_PATH_LENGTH = 500


async def _write_log(request: Request, *, status_code: int, latency_ms: float) -> None:
    raw_app_id = getattr(request.state, "application_id", None)
    raw_request_id = getattr(request.state, "request_id", None)
    application_id = raw_app_id if isinstance(raw_app_id, str) else None
    request_id = raw_request_id[:MAX_REQUEST_ID_LENGTH] if isinstance(raw_request_id, str) else None
    method = request.method[:MAX_METHOD_LENGTH]
    path = request.url.path[:MAX_PATH_LENGTH]
    try:
        async with SessionLocal() as session:
            session.add(
                ApiRequestLog(
                    id=new_id(),
                    application_id=application_id,
                    method=method,
                    path=path,
                    status_code=status_code,
                    latency_ms=latency_ms,
                    request_id=request_id,
                )
            )
            await session.commit()
    except Exception:
        logger.warning(
            "request_log_write_failed",
            extra={
                "extra_fields": {
                    "event": "request_log_write_failed",
                    "method": method,
                    "path": path,
                }
            },
        )


def register_request_logging(app: FastAPI) -> None:
    @app.middleware("http")
    async def request_logging(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.url.path in SKIP_PATHS:
            return await call_next(request)
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            latency_ms = round((time.perf_counter() - started) * 1000, 2)
            await _write_log(request, status_code=500, latency_ms=latency_ms)
            raise
        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        await _write_log(request, status_code=int(response.status_code), latency_ms=latency_ms)
        return response
