from __future__ import annotations

import asyncio
import os

from fastapi import UploadFile
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.constants import (
    ARCHIVE_NONE,
    ARCHIVE_ZIP,
    COMPRESSION_NONE,
    DEDUP_REJECT,
    DEDUP_REUSE,
    STATUS_ACTIVE,
    VISIBILITY_PUBLIC,
    ZIP_STORE_ARCHIVE,
    ZIP_STORE_EACH,
)
from app.core.errors import AppError
from app.core.logging import logger
from app.db.models import Application, FileObject, StorageProvider
from app.modules.files.common import (
    compression_for_storage,
    dedupe_lock_key,
    find_existing,
    validate_retention,
    validate_transform,
)
from app.modules.files.provider_upload import persist_file_row, upload_blob_to_provider
from app.shared.time import utc_now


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
    compression = compression_for_storage(
        compression=compression, compress_requested=compress_requested
    )
    validate_transform(
        compression=compression, archive_format=archive_format, bundle_mode=bundle_mode
    )
    data = upload.file
    data.seek(0)
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    from app.modules.files.transform import prepare_stored_blob, spool_to_temp

    raw_path, original_size, original_sha256 = await asyncio.to_thread(
        spool_to_temp, data, max_bytes=max_bytes
    )
    try:
        if visibility == VISIBILITY_PUBLIC and not app.allow_public_files:
            raise AppError("PUBLIC_FILES_DISABLED")
        exp, idle_days_n = validate_retention(
            retention_mode=retention_mode, expires_at=expires_at, idle_days=idle_days
        )
        is_archive = False
        archive_fmt: str | None = None
        bmode: str | None = None
        final_source_path = raw_path
        final_name = upload.filename or "file"
        final_content_type = upload.content_type or "application/octet-stream"
        final_original_size = original_size
        final_original_sha256 = original_sha256
        final_compression = compression
        if archive_format == ARCHIVE_ZIP and bundle_mode == ZIP_STORE_ARCHIVE:
            if compression != COMPRESSION_NONE:
                raise AppError(
                    "VALIDATION_ERROR",
                    message="Use compression for file content or archive_format=zip as container, not both",
                )
            from app.modules.files.transform import build_zip, make_temp_path

            zip_path = make_temp_path("sg-zip-")
            arcname = os.path.basename(final_name) or "file"
            await asyncio.to_thread(build_zip, [(arcname, raw_path)], zip_path)
            final_source_path = zip_path
            is_archive = True
            archive_fmt = ARCHIVE_ZIP
            bmode = ZIP_STORE_ARCHIVE
            final_name = final_name if final_name.lower().endswith(".zip") else f"{final_name}.zip"
            final_content_type = "application/zip"
            final_compression = COMPRESSION_NONE
        elif archive_format == ARCHIVE_ZIP and bundle_mode == ZIP_STORE_EACH:
            raise AppError(
                "VALIDATION_ERROR",
                message="bundle_mode=each requires a zip upload containing multiple files",
            )
        blob = await asyncio.to_thread(
            prepare_stored_blob,
            final_source_path,
            compression=final_compression,
            original_sha256=final_original_sha256,
            original_size=final_original_size,
        )
        try:
            if on_duplicate in {DEDUP_REUSE, DEDUP_REJECT}:
                await db.execute(
                    text("SELECT pg_advisory_xact_lock(:k)"),
                    {"k": dedupe_lock_key(app.id, final_original_sha256)},
                )
            existing = await find_existing(db, app_id=app.id, digest=final_original_sha256)
            if existing and on_duplicate in {DEDUP_REUSE, DEDUP_REJECT}:
                if on_duplicate == DEDUP_REJECT:
                    raise AppError("FILE_DUPLICATE")
                provider = (
                    await db.get(StorageProvider, existing.provider_id)
                    if existing.provider_id
                    else None
                )
                return existing, True, provider
            provider, key, adapter = await upload_blob_to_provider(
                db,
                blob_path=blob.path,
                blob_size=blob.stored_size,
                content_type=final_content_type,
                auto_switch=auto_switch,
                log_failure=True,
            )
            row = FileObject(
                id=key,
                application_id=app.id,
                provider_id=provider.id,
                provider_name=provider.name,
                storage_key=key,
                filename=final_name,
                content_type=final_content_type,
                size_bytes=blob.stored_size,
                sha256=final_original_sha256,
                visibility=visibility,
                status=STATUS_ACTIVE,
                retention_mode=retention_mode,
                expires_at=exp,  # type: ignore[arg-type]
                idle_days=idle_days_n,
                last_accessed_at=None,
                created_at=utc_now(),
                compression=final_compression,
                original_size_bytes=final_original_size,
                original_sha256=final_original_sha256,
                is_archive=is_archive,
                archive_format=archive_fmt,
                bundle_mode=bmode,
                original_filename=upload.filename or final_name,
            )
            row = await persist_file_row(db, row=row, provider=provider, adapter=adapter)
            logger.info(
                "file_stored file_id=%s app_id=%s provider_id=%s size=%s original_size=%s compression=%s archive=%s",
                row.id,
                app.id,
                provider.id,
                blob.stored_size,
                final_original_size,
                final_compression,
                archive_fmt,
            )
            return row, False, provider
        finally:
            if blob.path != raw_path and blob.path != final_source_path:
                try:
                    os.remove(blob.path)
                except OSError:
                    pass
            if final_source_path != raw_path:
                try:
                    os.remove(final_source_path)
                except OSError:
                    pass
    finally:
        try:
            os.remove(raw_path)
        except OSError:
            pass
