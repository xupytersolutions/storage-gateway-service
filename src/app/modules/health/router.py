import asyncio

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.core.config import settings
from app.db.session import engine
from app.shared.envelope import envelope

router = APIRouter(tags=["health"])


@router.get("/health")
async def health(request: Request) -> JSONResponse:
    return envelope(request, {"service": settings.app_name, "status": "ok"})


@router.get("/ready")
async def ready(request: Request) -> JSONResponse:
    checks: dict[str, str] = {}
    try:
        async with asyncio.timeout(settings.ready_timeout_seconds):
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception:
        checks["database"] = "error"

    ok = all(value == "ok" for value in checks.values())
    return envelope(
        request,
        {"status": "ready" if ok else "degraded", "checks": checks},
        status_code=200 if ok else 503,
    )
