from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import StorageProvider
from app.db.session import get_db_session
from app.modules.auth.service import current_admin
from app.modules.providers.schemas import ProviderCreate, ProviderOut, ProviderUpdate
from app.modules.providers.service import (
    check_provider_health,
    create_provider,
    get_provider,
    list_providers,
    update_provider,
)
from app.shared.envelope import envelope
from app.shared.pagination import PageParams, page_params

router = APIRouter(prefix="/admin/providers", tags=["admin-providers"])
Page = Annotated[PageParams, Depends(page_params)]


def _out(p: "StorageProvider") -> ProviderOut:
    return ProviderOut(
        id=p.id,
        name=p.name,
        type=p.type,
        enabled=p.enabled,
        priority=p.priority,
        config=dict(p.config or {}),
        max_file_size_bytes=p.max_file_size_bytes,
        max_total_bytes=p.max_total_bytes,
        health_status=p.health_status,
        last_health_at=p.last_health_at,
    )


@router.get("")
async def get_providers(
    request: Request,
    page: Page,
    type: str | None = Query(default=None),
    enabled: bool | None = Query(default=None),
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    await current_admin(db, request)
    items, total = await list_providers(db, page=page, provider_type=type, enabled=enabled)
    return envelope(
        request,
        [_out(p) for p in items],
        total=total,
        skip=page.skip,
        limit=page.limit,
    )


@router.post("", status_code=201)
async def post_provider(
    request: Request,
    payload: ProviderCreate,
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    await current_admin(db, request)
    p = await create_provider(db, payload)
    return envelope(request, _out(p), status_code=201)


@router.get("/{provider_id}")
async def get_provider_by_id(
    provider_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    await current_admin(db, request)
    p = await get_provider(db, provider_id)
    return envelope(request, _out(p))


@router.patch("/{provider_id}")
async def patch_provider(
    provider_id: str,
    request: Request,
    payload: ProviderUpdate,
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    await current_admin(db, request)
    p = await update_provider(db, provider_id, payload)
    return envelope(request, _out(p))


@router.post("/{provider_id}/health-check")
async def post_provider_health_check(
    provider_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    await current_admin(db, request)
    p = await check_provider_health(db, provider_id)
    return envelope(request, _out(p))
