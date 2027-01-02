from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ApiKey, Application
from app.db.session import get_db_session
from app.modules.applications.schemas import (
    ApiKeyCreate,
    ApiKeyCreatedOut,
    ApiKeyOut,
    ApplicationCreate,
    ApplicationOut,
    ApplicationUpdate,
)
from app.modules.applications.service import (
    create_api_key,
    create_application,
    list_api_keys,
    list_applications,
    revoke_api_key,
    rotate_api_key,
    update_application,
)
from app.modules.auth.service import current_admin
from app.shared.envelope import envelope
from app.shared.pagination import PageParams, page_params

router = APIRouter(prefix="/admin/applications", tags=["admin-applications"])
Page = Annotated[PageParams, Depends(page_params)]


def _app_out(a: Application) -> ApplicationOut:
    return ApplicationOut(
        id=a.id, name=a.name, slug=a.slug, status=a.status, allow_public_files=a.allow_public_files
    )


def _key_out(k: ApiKey) -> ApiKeyOut:
    return ApiKeyOut(
        id=k.id,
        application_id=k.application_id,
        name=k.name,
        key_prefix=k.key_prefix,
        scopes=list(k.scopes or []),
        status=k.status,
    )


@router.get("")
async def list_apps(
    request: Request,
    page: Page,
    status: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    await current_admin(db, request)
    apps, total = await list_applications(db, page=page, status=status)
    return envelope(
        request,
        [_app_out(a) for a in apps],
        total=total,
        skip=page.skip,
        limit=page.limit,
    )


@router.post("", status_code=201)
async def create_app(
    request: Request,
    payload: ApplicationCreate,
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    admin = await current_admin(db, request)
    app = await create_application(
        db, name=payload.name, allow_public_files=payload.allow_public_files, admin_id=admin.id
    )
    return envelope(request, _app_out(app), status_code=201)


@router.patch("/{app_id}")
async def patch_app(
    app_id: str,
    request: Request,
    payload: ApplicationUpdate,
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    await current_admin(db, request)
    app = await update_application(
        db,
        app_id,
        name=payload.name,
        status=payload.status,
        allow_public_files=payload.allow_public_files,
    )
    return envelope(request, _app_out(app))


@router.get("/{app_id}/keys")
async def get_keys(
    app_id: str,
    request: Request,
    page: Page,
    status: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    await current_admin(db, request)
    keys, total = await list_api_keys(db, app_id=app_id, page=page, status=status)
    return envelope(
        request,
        [_key_out(k) for k in keys],
        total=total,
        skip=page.skip,
        limit=page.limit,
    )


@router.post("/{app_id}/keys", status_code=201)
async def post_key(
    app_id: str,
    request: Request,
    payload: ApiKeyCreate,
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    await current_admin(db, request)
    key, plaintext = await create_api_key(
        db, app_id=app_id, name=payload.name, scopes=payload.scopes
    )
    return envelope(
        request, ApiKeyCreatedOut(**_key_out(key).model_dump(), key=plaintext), status_code=201
    )


@router.post("/{app_id}/keys/{key_id}/revoke")
async def post_revoke(
    app_id: str,
    key_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    await current_admin(db, request)
    key = await revoke_api_key(db, app_id=app_id, key_id=key_id)
    return envelope(request, _key_out(key))


@router.post("/{app_id}/keys/{key_id}/rotate")
async def post_rotate(
    app_id: str,
    key_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    await current_admin(db, request)
    key, plaintext = await rotate_api_key(db, app_id=app_id, key_id=key_id)
    return envelope(request, ApiKeyCreatedOut(**_key_out(key).model_dump(), key=plaintext))
