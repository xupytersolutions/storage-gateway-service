from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import (
    FILE_SCOPE_DELETE,
    FILE_SCOPE_READ,
    STATUS_ACTIVE,
    STATUS_DELETED,
)
from app.core.errors import AppError
from app.core.logging import logger
from app.db.models import ApiKey, Application, FileObject, StorageProvider
from app.db.session import get_db_session
from app.modules.files.common import resolve_file_url
from app.modules.files.deps import require_file_scope
from app.modules.files.helpers import file_out, force_gateway
from app.modules.files.storage.factory import build_storage
from app.shared.envelope import envelope
from app.shared.pagination import PageParams, page_params, sort_spec
from app.shared.time import utc_now

router = APIRouter(prefix="/files", tags=["files"])
Page = Annotated[PageParams, Depends(page_params)]


async def _out_with_url(db: AsyncSession, row: FileObject) -> dict[str, object]:
    provider = await db.get(StorageProvider, row.provider_id) if row.provider_id else None
    url = await resolve_file_url(
        provider,
        file_id=row.id,
        storage_key=row.storage_key,
        visibility=row.visibility,
        force_gateway=force_gateway(row),
    )
    return file_out(row, url=url).model_dump()


@router.get("")
async def list_files(
    request: Request,
    page: Page,
    visibility: Literal["private", "public"] | None = Query(default=None),
    content_type: str | None = Query(default=None, max_length=200),
    ctx: tuple[ApiKey, Application] = Depends(require_file_scope(FILE_SCOPE_READ)),  # noqa: B008
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    _, app = ctx
    visibility = visibility or page.filters.get("visibility")  # type: ignore[assignment]
    content_type = content_type or page.filters.get("content_type")
    conditions = [
        FileObject.application_id == app.id,
        FileObject.status == STATUS_ACTIVE,
    ]
    if page.search:
        conditions.append(FileObject.filename.ilike(f"%{page.search}%"))
    if visibility:
        conditions.append(FileObject.visibility == visibility)
    if content_type:
        conditions.append(FileObject.content_type == content_type)
    total_res = await db.execute(select(func.count()).select_from(FileObject).where(*conditions))
    total = int(total_res.scalar_one() or 0)
    columns = {
        "filename": FileObject.filename,
        "size_bytes": FileObject.size_bytes,
        "created_at": FileObject.created_at,
        "last_accessed_at": FileObject.last_accessed_at,
    }
    field, descending = sort_spec(
        page, default="created_at", allowed=set(columns), default_desc=True
    )
    column = columns.get(field, FileObject.created_at)
    ordering = column.desc() if descending else column.asc()
    res = await db.execute(
        select(FileObject).where(*conditions).order_by(ordering).offset(page.skip).limit(page.limit)
    )
    items = [await _out_with_url(db, row) for row in res.scalars().all()]
    return envelope(request, items, total=total, skip=page.skip, limit=page.limit)


@router.get("/{file_id}")
async def get_file(
    file_id: str,
    request: Request,
    ctx: tuple[ApiKey, Application] = Depends(require_file_scope(FILE_SCOPE_READ)),  # noqa: B008
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    _, app = ctx
    row = await db.get(FileObject, file_id)
    if not row or row.application_id != app.id or row.status != STATUS_ACTIVE:
        raise AppError("FILE_NOT_FOUND")
    resp = envelope(request, await _out_with_url(db, row))
    resp.headers["Cache-Control"] = "no-store"
    return resp


@router.delete("/{file_id}", status_code=204)
async def delete_file(
    file_id: str,
    request: Request,
    ctx: tuple[ApiKey, Application] = Depends(require_file_scope(FILE_SCOPE_DELETE)),  # noqa: B008
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    _, app = ctx
    row = await db.get(FileObject, file_id)
    if not row or row.application_id != app.id or row.status != STATUS_ACTIVE:
        raise AppError("FILE_NOT_FOUND")
    provider = await db.get(StorageProvider, row.provider_id) if row.provider_id else None
    if provider:
        adapter = build_storage(provider)
        try:
            await adapter.delete(key=row.storage_key)
        except Exception as exc:
            logger.warning(
                "file_delete_storage_failed file_id=%s provider_id=%s", row.id, provider.id
            )
            raise AppError("PROVIDER_UNAVAILABLE") from exc
    row.status = STATUS_DELETED
    row.deleted_at = utc_now()
    await db.commit()
    return Response(status_code=204)
