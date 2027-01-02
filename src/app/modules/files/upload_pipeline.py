from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass

from fastapi import UploadFile
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.constants import (
    ARCHIVE_ZIP,
    COMPRESSION_NONE,
    DEDUP_REJECT,
    DEDUP_REUSE,
    STATUS_ACTIVE,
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
    validate_transform,
)
from app.modules.files.provider_upload import persist_file_row, upload_blob_to_provider
from app.modules.files.transform_compress import StoredBlob
from app.shared.time import utc_now


@dataclass
class PreparedUpload:
    raw_path: str
    source_path: str
    name: str
    content_type: str
    original_size: int
    original_sha256: str
    compression: str
    is_archive: bool = False
    archive_format: str | None = None
    bundle_mode: str | None = None


def safe_remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


async def prepare_upload_spool(
    upload: UploadFile,
    *,
    compression: str,
    compress_requested: bool,
    archive_format: str,
    bundle_mode: str | None,
) -> PreparedUpload:
    compression = compression_for_storage(
        compression=compression, compress_requested=compress_requested
    )
    validate_transform(
        compression=compression, archive_format=archive_format, bundle_mode=bundle_mode
    )
    data = upload.file
    data.seek(0)
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    from app.modules.files.transform import spool_to_temp

    raw_path, original_size, original_sha256 = await asyncio.to_thread(
        spool_to_temp, data, max_bytes=max_bytes
    )
    return PreparedUpload(
        raw_path=raw_path,
        source_path=raw_path,
        name=upload.filename or "file",
        content_type=upload.content_type or "application/octet-stream",
        original_size=original_size,
        original_sha256=original_sha256,
        compression=compression,
    )


async def prepare_archive_source(
    prepared: PreparedUpload,
    *,
    archive_format: str,
    bundle_mode: str | None,
) -> None:
    if archive_format == ARCHIVE_ZIP and bundle_mode == ZIP_STORE_ARCHIVE:
        if prepared.compression != COMPRESSION_NONE:
            raise AppError(
                "VALIDATION_ERROR",
                message="Use compression for file content or archive_format=zip as container, not both",
            )
        from app.modules.files.transform import build_zip, make_temp_path

        zip_path = make_temp_path("sg-zip-")
        arcname = os.path.basename(prepared.name) or "file"
        await asyncio.to_thread(build_zip, [(arcname, prepared.raw_path)], zip_path)
        prepared.source_path = zip_path
        prepared.is_archive = True
        prepared.archive_format = ARCHIVE_ZIP
        prepared.bundle_mode = ZIP_STORE_ARCHIVE
        prepared.name = (
            prepared.name if prepared.name.lower().endswith(".zip") else f"{prepared.name}.zip"
        )
        prepared.content_type = "application/zip"
        prepared.compression = COMPRESSION_NONE
    elif archive_format == ARCHIVE_ZIP and bundle_mode == ZIP_STORE_EACH:
        raise AppError(
            "VALIDATION_ERROR",
            message="bundle_mode=each requires a zip upload containing multiple files",
        )


async def prepare_upload_blob(prepared: PreparedUpload) -> StoredBlob:
    from app.modules.files.transform import prepare_stored_blob

    return await asyncio.to_thread(
        prepare_stored_blob,
        prepared.source_path,
        compression=prepared.compression,
        original_sha256=prepared.original_sha256,
        original_size=prepared.original_size,
    )


async def resolve_upload_duplicate(
    db: AsyncSession,
    *,
    app: Application,
    digest: str,
    on_duplicate: str,
) -> tuple[FileObject, bool, StorageProvider | None] | None:
    if on_duplicate in {DEDUP_REUSE, DEDUP_REJECT}:
        await db.execute(
            text("SELECT pg_advisory_xact_lock(:k)"),
            {"k": dedupe_lock_key(app.id, digest)},
        )
    existing = await find_existing(db, app_id=app.id, digest=digest)
    if not existing or on_duplicate not in {DEDUP_REUSE, DEDUP_REJECT}:
        return None
    if on_duplicate == DEDUP_REJECT:
        raise AppError("FILE_DUPLICATE")
    provider = await db.get(StorageProvider, existing.provider_id) if existing.provider_id else None
    return existing, True, provider


def build_upload_row(
    *,
    app: Application,
    provider: StorageProvider,
    key: str,
    prepared: PreparedUpload,
    visibility: str,
    retention_mode: str,
    expires_at: object,
    idle_days: int | None,
    stored_size: int,
    original_filename: str | None,
) -> FileObject:
    return FileObject(
        id=key,
        application_id=app.id,
        provider_id=provider.id,
        provider_name=provider.name,
        storage_key=key,
        filename=prepared.name,
        content_type=prepared.content_type,
        size_bytes=stored_size,
        sha256=prepared.original_sha256,
        visibility=visibility,
        status=STATUS_ACTIVE,
        retention_mode=retention_mode,
        expires_at=expires_at,  # type: ignore[arg-type]
        idle_days=idle_days,
        last_accessed_at=None,
        created_at=utc_now(),
        compression=prepared.compression,
        original_size_bytes=prepared.original_size,
        original_sha256=prepared.original_sha256,
        is_archive=prepared.is_archive,
        archive_format=prepared.archive_format,
        bundle_mode=prepared.bundle_mode,
        original_filename=original_filename or prepared.name,
    )


async def store_uploaded_blob(
    db: AsyncSession,
    *,
    app: Application,
    prepared: PreparedUpload,
    blob: StoredBlob,
    visibility: str,
    auto_switch: bool,
    retention_mode: str,
    expires_at: object,
    idle_days: int | None,
    original_filename: str | None,
) -> tuple[FileObject, StorageProvider]:
    provider, key, adapter = await upload_blob_to_provider(
        db,
        blob_path=blob.path,
        blob_size=blob.stored_size,
        content_type=prepared.content_type,
        auto_switch=auto_switch,
        log_failure=True,
    )
    row = build_upload_row(
        app=app,
        provider=provider,
        key=key,
        prepared=prepared,
        visibility=visibility,
        retention_mode=retention_mode,
        expires_at=expires_at,
        idle_days=idle_days,
        stored_size=blob.stored_size,
        original_filename=original_filename,
    )
    row = await persist_file_row(db, row=row, provider=provider, adapter=adapter)
    logger.info(
        "file_stored file_id=%s app_id=%s provider_id=%s size=%s original_size=%s compression=%s archive=%s",
        row.id,
        app.id,
        provider.id,
        blob.stored_size,
        prepared.original_size,
        prepared.compression,
        prepared.archive_format,
    )
    return row, provider


def cleanup_upload_artifacts(*, prepared: PreparedUpload, blob_path: str) -> None:
    if blob_path != prepared.raw_path and blob_path != prepared.source_path:
        safe_remove(blob_path)
    if prepared.source_path != prepared.raw_path:
        safe_remove(prepared.source_path)
