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
from app.db.models import ApiKey, Application
from app.db.session import get_db_session
from app.modules.files.deps import require_file_scope
from app.modules.files.upload_dispatch import (
    dispatch_standard,
    dispatch_zip_archive,
    dispatch_zip_each,
)
from app.shared.envelope import envelope

router = APIRouter(prefix="/files", tags=["files"])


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
    if archive_format == "zip" and bundle_mode == "each":
        items = await dispatch_zip_each(
            db,
            app=app,
            uploads=file,
            visibility=visibility,
            on_duplicate=on_duplicate,
            auto_switch=auto_switch,
            retention_mode=retention_mode,
            idle_days=idle_days,
            compression=compression,
            compress_requested=compress,
        )
    elif archive_format == "zip" and bundle_mode == "archive" and len(file) > 1:
        archive_name = request.headers.get("x-archive-name") or "bundle.zip"
        items = await dispatch_zip_archive(
            db,
            app=app,
            uploads=file,
            visibility=visibility,
            on_duplicate=on_duplicate,
            auto_switch=auto_switch,
            retention_mode=retention_mode,
            idle_days=idle_days,
            archive_name=archive_name,
        )
    else:
        items = await dispatch_standard(
            db,
            app=app,
            uploads=file,
            visibility=visibility,
            on_duplicate=on_duplicate,
            auto_switch=auto_switch,
            retention_mode=retention_mode,
            idle_days=idle_days,
            compression=compression,
            compress_requested=compress,
            archive_format=archive_format,
            bundle_mode=bundle_mode,
        )
    return envelope(request, items, status_code=201, total=len(items))
