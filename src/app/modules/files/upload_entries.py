from __future__ import annotations

import asyncio
import hashlib
import os

from fastapi import UploadFile
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.constants import (
    COMPRESSION_NONE,
    DEDUP_REJECT,
    DEDUP_REUSE,
    STATUS_ACTIVE,
    VISIBILITY_PUBLIC,
)
from app.core.errors import AppError
from app.db.models import Application, FileObject, StorageProvider
from app.modules.files.common import (
    compression_for_storage,
    dedupe_lock_key,
    find_existing,
    validate_retention,
)
from app.modules.files.provider_upload import persist_file_row, upload_blob_to_provider
from app.shared.time import utc_now


def _hash_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(64 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


async def store_zip_entries_as_files(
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
) -> list[tuple[FileObject, bool, StorageProvider | None]]:
    compression = compression_for_storage(
        compression=compression, compress_requested=compress_requested
    )
    if visibility == VISIBILITY_PUBLIC and not app.allow_public_files:
        raise AppError("PUBLIC_FILES_DISABLED")
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    from app.modules.files.transform import prepare_stored_blob, safe_extract_zip, spool_to_temp

    upload.file.seek(0)
    zip_path, _, _ = await asyncio.to_thread(spool_to_temp, upload.file, max_bytes=max_bytes)
    results: list[tuple[FileObject, bool, StorageProvider | None]] = []
    extracted: list[tuple[str, str, int]] = []
    try:
        extracted = await asyncio.to_thread(
            safe_extract_zip, zip_path, max_total_bytes=max_bytes, max_entry_bytes=max_bytes
        )
        if not extracted:
            raise AppError("VALIDATION_ERROR", message="Zip archive is empty")
        for arcname, entry_path, entry_size in extracted:
            original_sha = await asyncio.to_thread(_hash_file, entry_path)
            blob = await asyncio.to_thread(
                prepare_stored_blob,
                entry_path,
                compression=compression,
                original_sha256=original_sha,
                original_size=entry_size,
            )
            try:
                if on_duplicate in {DEDUP_REUSE, DEDUP_REJECT}:
                    await db.execute(
                        text("SELECT pg_advisory_xact_lock(:k)"),
                        {"k": dedupe_lock_key(app.id, original_sha)},
                    )
                existing = await find_existing(db, app_id=app.id, digest=original_sha)
                if existing and on_duplicate in {DEDUP_REUSE, DEDUP_REJECT}:
                    if on_duplicate == DEDUP_REJECT:
                        raise AppError("FILE_DUPLICATE")
                    provider = (
                        await db.get(StorageProvider, existing.provider_id)
                        if existing.provider_id
                        else None
                    )
                    results.append((existing, True, provider))
                    continue
                exp, idle_days_n = validate_retention(
                    retention_mode=retention_mode, expires_at=expires_at, idle_days=idle_days
                )
                provider, key, adapter = await upload_blob_to_provider(
                    db,
                    blob_path=blob.path,
                    blob_size=blob.stored_size,
                    content_type="application/octet-stream",
                    auto_switch=auto_switch,
                )
                basename = os.path.basename(arcname) or key
                row = FileObject(
                    id=key,
                    application_id=app.id,
                    provider_id=provider.id,
                    provider_name=provider.name,
                    storage_key=key,
                    filename=basename,
                    content_type="application/octet-stream",
                    size_bytes=blob.stored_size,
                    sha256=original_sha,
                    visibility=visibility,
                    status=STATUS_ACTIVE,
                    retention_mode=retention_mode,
                    expires_at=exp,
                    idle_days=idle_days_n,  # type: ignore[arg-type]
                    last_accessed_at=None,
                    created_at=utc_now(),
                    compression=compression,
                    original_size_bytes=entry_size,
                    original_sha256=original_sha,
                    is_archive=False,
                    archive_format=None,
                    bundle_mode=None,
                    original_filename=basename,
                )
                row = await persist_file_row(db, row=row, provider=provider, adapter=adapter)
                results.append((row, False, provider))
            finally:
                if blob.path != entry_path:
                    try:
                        os.remove(blob.path)
                    except OSError:
                        pass
        return results
    finally:
        try:
            os.remove(zip_path)
        except OSError:
            pass
        for _, path, _ in extracted:
            try:
                os.remove(path)
            except OSError:
                pass
