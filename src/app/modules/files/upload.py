from __future__ import annotations

from fastapi import UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import ARCHIVE_NONE, COMPRESSION_NONE, VISIBILITY_PUBLIC
from app.core.errors import AppError
from app.db.models import Application, FileObject, StorageProvider
from app.modules.files.common import validate_retention
from app.modules.files.upload_pipeline import (
    cleanup_upload_artifacts,
    prepare_archive_source,
    prepare_upload_blob,
    prepare_upload_spool,
    resolve_upload_duplicate,
    safe_remove,
    store_uploaded_blob,
)


async def store_upload(
    db: AsyncSession,
    *,
    app: Application,
    upload: UploadFile,
    visibility: str,
    on_duplicate: str,
    auto_switch: bool,
    retention_mode: str,
    expires_at: object,
    idle_days: int | None,
    compression: str = COMPRESSION_NONE,
    compress_requested: bool = False,
    archive_format: str = ARCHIVE_NONE,
    bundle_mode: str | None = None,
) -> tuple[FileObject, bool, StorageProvider | None]:
    prepared = await prepare_upload_spool(
        upload,
        compression=compression,
        compress_requested=compress_requested,
        archive_format=archive_format,
        bundle_mode=bundle_mode,
    )
    try:
        if visibility == VISIBILITY_PUBLIC and not app.allow_public_files:
            raise AppError("PUBLIC_FILES_DISABLED")
        exp, idle_days_n = validate_retention(
            retention_mode=retention_mode, expires_at=expires_at, idle_days=idle_days
        )
        await prepare_archive_source(
            prepared, archive_format=archive_format, bundle_mode=bundle_mode
        )
        blob = await prepare_upload_blob(prepared)
        try:
            duplicate = await resolve_upload_duplicate(
                db,
                app=app,
                digest=prepared.original_sha256,
                on_duplicate=on_duplicate,
            )
            if duplicate is not None:
                return duplicate
            row, provider = await store_uploaded_blob(
                db,
                app=app,
                prepared=prepared,
                blob=blob,
                visibility=visibility,
                auto_switch=auto_switch,
                retention_mode=retention_mode,
                expires_at=exp,
                idle_days=idle_days_n,
                original_filename=upload.filename,
            )
            return row, False, provider
        finally:
            cleanup_upload_artifacts(prepared=prepared, blob_path=blob.path)
    finally:
        safe_remove(prepared.raw_path)
