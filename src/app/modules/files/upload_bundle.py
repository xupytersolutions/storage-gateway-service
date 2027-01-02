from __future__ import annotations

import asyncio
import hashlib
import os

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
    VISIBILITY_PUBLIC,
    ZIP_STORE_ARCHIVE,
)
from app.core.errors import AppError
from app.db.models import Application, FileObject, StorageProvider
from app.modules.files.common import dedupe_lock_key, find_existing, validate_retention
from app.modules.files.provider_upload import persist_file_row, upload_blob_to_provider
from app.shared.time import utc_now


def _safe_remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


async def _collect_bundle_members(
    uploads: list[UploadFile],
    max_bytes: int,
    temp_paths: list[str],
) -> tuple[list[tuple[str, str]], int, str]:
    from app.modules.files.transform import spool_to_temp

    members: list[tuple[str, str]] = []
    total_original = 0
    digest = hashlib.sha256()
    for up in uploads:
        up.file.seek(0)
        path, size, part_digest = await asyncio.to_thread(
            spool_to_temp, up.file, max_bytes=max_bytes
        )
        temp_paths.append(path)
        total_original += size
        if total_original > max_bytes:
            raise AppError("FILE_TOO_LARGE", message="Archive contents exceed max allowed size")
        digest.update(part_digest.encode())
        members.append((os.path.basename(up.filename or f"file-{len(members) + 1}"), path))
    return members, total_original, digest.hexdigest()


def _build_bundle_row(
    *,
    app: Application,
    provider: StorageProvider,
    key: str,
    name: str,
    visibility: str,
    retention_mode: str,
    expires_at: object,
    idle_days_n: int | None,
    stored_size: int,
    original_sha: str,
    total_original: int,
) -> FileObject:
    return FileObject(
        id=key,
        application_id=app.id,
        provider_id=provider.id,
        provider_name=provider.name,
        storage_key=key,
        filename=name,
        content_type="application/zip",
        size_bytes=stored_size,
        sha256=original_sha,
        visibility=visibility,
        status=STATUS_ACTIVE,
        retention_mode=retention_mode,
        expires_at=expires_at,
        idle_days=idle_days_n,  # type: ignore[arg-type]
        last_accessed_at=None,
        created_at=utc_now(),
        compression=COMPRESSION_NONE,
        original_size_bytes=total_original,
        original_sha256=original_sha,
        is_archive=True,
        archive_format=ARCHIVE_ZIP,
        bundle_mode=ZIP_STORE_ARCHIVE,
        original_filename=name,
    )


async def _store_bundle_record(
    db: AsyncSession,
    *,
    app: Application,
    blob_path: str,
    stored_size: int,
    original_sha: str,
    total_original: int,
    visibility: str,
    on_duplicate: str,
    auto_switch: bool,
    retention_mode: str,
    expires_at: object,
    idle_days: int | None,
    archive_name: str,
) -> tuple[FileObject, bool, StorageProvider | None]:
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
            await db.get(StorageProvider, existing.provider_id) if existing.provider_id else None
        )
        return existing, True, provider
    exp, idle_days_n = validate_retention(
        retention_mode=retention_mode, expires_at=expires_at, idle_days=idle_days
    )
    provider, key, adapter = await upload_blob_to_provider(
        db,
        blob_path=blob_path,
        blob_size=stored_size,
        content_type="application/zip",
        auto_switch=auto_switch,
    )
    name = archive_name if archive_name.lower().endswith(".zip") else f"{archive_name}.zip"
    row = _build_bundle_row(
        app=app,
        provider=provider,
        key=key,
        name=name,
        visibility=visibility,
        retention_mode=retention_mode,
        expires_at=exp,
        idle_days_n=idle_days_n,
        stored_size=stored_size,
        original_sha=original_sha,
        total_original=total_original,
    )
    row = await persist_file_row(db, row=row, provider=provider, adapter=adapter)
    return row, False, provider


async def store_files_as_zip_archive(
    db: AsyncSession,
    *,
    app: Application,
    uploads: list[UploadFile],
    visibility: str,
    on_duplicate: str,
    auto_switch: bool,
    retention_mode: str,
    expires_at: object,
    idle_days: int | None,
    archive_name: str = "bundle.zip",
) -> tuple[FileObject, bool, StorageProvider | None]:
    if visibility == VISIBILITY_PUBLIC and not app.allow_public_files:
        raise AppError("PUBLIC_FILES_DISABLED")
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    from app.modules.files.transform import build_zip, make_temp_path, prepare_stored_blob

    temp_paths: list[str] = []
    try:
        members, total_original, original_sha = await _collect_bundle_members(
            uploads, max_bytes, temp_paths
        )
        zip_path = make_temp_path("sg-zip-")
        temp_paths.append(zip_path)
        await asyncio.to_thread(build_zip, members, zip_path)
        blob = await asyncio.to_thread(
            prepare_stored_blob,
            zip_path,
            compression=COMPRESSION_NONE,
            original_sha256=original_sha,
            original_size=total_original,
        )
        try:
            return await _store_bundle_record(
                db,
                app=app,
                blob_path=blob.path,
                stored_size=blob.stored_size,
                original_sha=original_sha,
                total_original=total_original,
                visibility=visibility,
                on_duplicate=on_duplicate,
                auto_switch=auto_switch,
                retention_mode=retention_mode,
                expires_at=expires_at,
                idle_days=idle_days,
                archive_name=archive_name,
            )
        finally:
            if blob.path != zip_path:
                _safe_remove(blob.path)
    finally:
        for path in temp_paths:
            _safe_remove(path)
