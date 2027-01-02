from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.config import settings
from app.modules.health.service import readiness_status
from app.shared.envelope import envelope

router = APIRouter(tags=["health"])


@router.get("/health")
async def health(request: Request) -> JSONResponse:
    return envelope(request, {"service": settings.app_name, "status": "ok"})


@router.get("/ready")
async def ready(request: Request) -> JSONResponse:
    ok, checks = await readiness_status()
    return envelope(
        request,
        {"status": "ready" if ok else "degraded", "checks": checks},
        status_code=200 if ok else 503,
    )
