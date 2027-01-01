from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.constants import (
    ARCHIVE_NONE,
    COMPRESSION_NONE,
    DEDUP_REUSE,
    FILE_SCOPE_WRITE,
    RETENTION_KEEP,
    VISIBILITY_PRIVATE,
)
from app.core.errors import AppError
from app.db.models import ApiKey, Application, FileObject
from app.db.session import get_db_session
from app.modules.files.common import resolve_file_url
from app.modules.files.deps import require_file_scope
from app.modules.files.helpers import file_out, force_gateway
from app.modules.files.service import (
    store_files_as_zip_archive,
    store_upload,
    store_zip_entries_as_files,
)
from app.shared.envelope import envelope

router = APIRouter(prefix="/files", tags=["files"])


def _item(row: FileObject, *, url: str | None, deduped: bool) -> dict[str, object]:
    return file_out(row, url=url, deduped=deduped).model_dump()


@router.post("", status_code=201)
async def upload_files(
    request: Request,
    file: list[UploadFile] = File(...),  # noqa: B008
    visibility: Literal["private", "public"] = Form(default=VISIBILITY_PRIVATE),
    on_duplicate: Literal["allow", "reuse", "reject"] = Form(default=DEDUP_REUSE),
    auto_switch: bool = Form(default=settings.default_auto_switch),
    retention_mode: Literal["keep", "expires_at", "idle"] = Form(default=RETENTION_KEEP),
    idle_days: int | None = Form(default=None),
    compression: Literal["none", "gzip", "zstd"] = Form(default=COMPRESSION_NONE),
    compress: bool = Form(default=False),
    archive_format: Literal["none", "zip"] = Form(default=ARCHIVE_NONE),
    bundle_mode: Literal["archive", "each"] | None = Form(default=None),
    ctx: tuple[ApiKey, Application] = Depends(require_file_scope(FILE_SCOPE_WRITE)),  # noqa: B008
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    _, app = ctx
    items: list[dict[str, object]] = []
    if archive_format == "zip" and bundle_mode == "each":
        if len(file) != 1:
            raise AppError(
                "VALIDATION_ERROR", message="bundle_mode=each expects a single zip upload"
            )
        rows = await store_zip_entries_as_files(
            db,
            app=app,
            upload=file[0],
            visibility=visibility,
            on_duplicate=on_duplicate,
            auto_switch=auto_switch,
            retention_mode=retention_mode,
            expires_at=None,
            idle_days=idle_days,
            compression=compression,
            compress_requested=compress,
        )
        for row, deduped, provider in rows:
            url = await resolve_file_url(
                provider,
                file_id=row.id,
                storage_key=row.storage_key,
                visibility=row.visibility,
                force_gateway=force_gateway(row),
            )
            items.append(_item(row, url=url, deduped=deduped))
        return envelope(request, items, status_code=201, total=len(items))

    if archive_format == "zip" and bundle_mode == "archive" and len(file) > 1:
        row, deduped, provider = await store_files_as_zip_archive(
            db,
            app=app,
            uploads=file,
            visibility=visibility,
            on_duplicate=on_duplicate,
            auto_switch=auto_switch,
            retention_mode=retention_mode,
            expires_at=None,
            idle_days=idle_days,
            archive_name=request.headers.get("x-archive-name") or "bundle.zip",
        )
        url = await resolve_file_url(
            provider,
            file_id=row.id,
            storage_key=row.storage_key,
            visibility=row.visibility,
            force_gateway=True,
        )
        items.append(_item(row, url=url, deduped=deduped))
        return envelope(request, items, status_code=201, total=len(items))

    for upload in file:
        row, deduped, provider = await store_upload(
            db,
            app=app,
            upload=upload,
            visibility=visibility,
            on_duplicate=on_duplicate,
            auto_switch=auto_switch,
            retention_mode=retention_mode,
            expires_at=None,
            idle_days=idle_days,
            compression=compression,
            compress_requested=compress,
            archive_format=archive_format,
            bundle_mode=bundle_mode,
        )
        url = await resolve_file_url(
            provider,
            file_id=row.id,
            storage_key=row.storage_key,
            visibility=row.visibility,
            force_gateway=force_gateway(row),
        )
        items.append(_item(row, url=url, deduped=deduped))
    return envelope(request, items, status_code=201, total=len(items))
