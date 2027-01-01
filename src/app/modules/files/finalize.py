from __future__ import annotations

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import (
    ARCHIVE_ZIP,
    DEDUP_REJECT,
    DEDUP_REUSE,
    STATUS_ACTIVE,
    UPLOAD_CAP_COMPLETED,
    UPLOAD_CAP_EXPIRED,
    UPLOAD_CAP_PENDING,
    UPLOAD_CAP_UPLOADING,
)
from app.core.errors import AppError
from app.core.logging import logger
from app.db.models import Application, FileObject, StorageProvider, UploadCapability
from app.modules.files.common import (
    capability_expired,
    dedupe_lock_key,
    delete_provider_object,
    find_existing,
)
from app.shared.ids import new_id
from app.shared.time import utc_now


async def finalize_upload_capability(
    db: AsyncSession,
    *,
    capability_id: str,
    lease_owner: str,
    size_bytes: int,
    digest: str,
    original_size_bytes: int | None = None,
    original_sha256: str | None = None,
) -> tuple[FileObject, bool]:
    now = utc_now()
    res = await db.execute(
        select(UploadCapability).where(UploadCapability.id == capability_id).with_for_update()
    )
    cap = res.scalar_one_or_none()
    if not cap:
        raise AppError("UPLOAD_URL_NOT_FOUND")
    if cap.status == UPLOAD_CAP_COMPLETED and cap.file_id:
        existing = await db.get(FileObject, cap.file_id)
        if existing:
            return existing, True
        raise AppError("UPLOAD_URL_CONSUMED")
    if cap.status != UPLOAD_CAP_UPLOADING or cap.lease_owner != lease_owner:
        raise AppError("UPLOAD_URL_BUSY")
    if cap.lease_expires_at and cap.lease_expires_at <= now:
        cap.status = UPLOAD_CAP_PENDING
        cap.lease_owner = None
        cap.lease_expires_at = None
        cap.updated_at = now
        await db.commit()
        raise AppError("UPLOAD_URL_EXPIRED")
    if capability_expired(cap):
        cap.status = UPLOAD_CAP_EXPIRED
        cap.lease_owner = None
        cap.lease_expires_at = None
        cap.updated_at = now
        await db.commit()
        raise AppError("UPLOAD_URL_EXPIRED")
    if size_bytes > cap.max_size_bytes:
        raise AppError("FILE_TOO_LARGE")
    app = await db.get(Application, cap.application_id)
    if not app or app.status != STATUS_ACTIVE:
        raise AppError("APPLICATION_DISABLED")

    orig_digest = original_sha256 or digest
    orig_size = original_size_bytes if original_size_bytes is not None else size_bytes

    if cap.on_duplicate in {DEDUP_REUSE, DEDUP_REJECT}:
        await db.execute(
            text("SELECT pg_advisory_xact_lock(:k)"), {"k": dedupe_lock_key(app.id, orig_digest)}
        )
    existing = await find_existing(db, app_id=app.id, digest=orig_digest)
    if existing and cap.on_duplicate in {DEDUP_REUSE, DEDUP_REJECT}:
        if cap.on_duplicate == DEDUP_REJECT:
            stale_provider_id = cap.staging_provider_id
            stale_key = cap.staging_storage_key
            cap.status = "failed"
            cap.failure_reason = "duplicate"
            cap.lease_owner = None
            cap.lease_expires_at = None
            cap.updated_at = now
            cap.staging_provider_id = None
            cap.staging_provider_name = None
            cap.staging_storage_key = None
            cap.staging_sha256 = None
            cap.staging_size_bytes = None
            await db.commit()
            await delete_provider_object(stale_provider_id, stale_key)
            raise AppError("FILE_DUPLICATE")
        stale_provider_id = cap.staging_provider_id
        stale_key = cap.staging_storage_key
        cap.status = UPLOAD_CAP_COMPLETED
        cap.file_id = existing.id
        cap.completed_at = now
        cap.updated_at = now
        cap.lease_owner = None
        cap.lease_expires_at = None
        cap.staging_sha256 = orig_digest
        cap.staging_size_bytes = size_bytes
        cap.staging_provider_id = None
        cap.staging_provider_name = None
        cap.staging_storage_key = None
        cap.failure_reason = None
        await db.commit()
        await delete_provider_object(stale_provider_id, stale_key)
        return existing, True

    if not cap.staging_provider_id or not cap.staging_storage_key:
        raise AppError("PROVIDER_UNAVAILABLE")
    provider = await db.get(StorageProvider, cap.staging_provider_id)
    if not provider:
        raise AppError("PROVIDER_NOT_FOUND")

    file_id = new_id()
    final_key = cap.staging_storage_key
    row = FileObject(
        id=file_id,
        application_id=app.id,
        provider_id=provider.id,
        provider_name=provider.name,
        storage_key=final_key,
        filename=cap.filename or file_id,
        content_type=cap.staging_content_type or "application/octet-stream",
        size_bytes=size_bytes,
        sha256=orig_digest,
        visibility=cap.visibility,
        status=STATUS_ACTIVE,
        retention_mode=cap.retention_mode,
        expires_at=cap.retention_expires_at,
        idle_days=cap.idle_days,
        last_accessed_at=None,
        created_at=now,
        compression=getattr(cap, "compression", "none") or "none",
        original_size_bytes=orig_size,
        original_sha256=orig_digest,
        is_archive=(getattr(cap, "archive_format", "none") == ARCHIVE_ZIP),
        archive_format=(
            getattr(cap, "archive_format", None)
            if getattr(cap, "archive_format", "none") != "none"
            else None
        ),
        bundle_mode=getattr(cap, "bundle_mode", None),
        original_filename=cap.filename or file_id,
    )
    db.add(row)
    cap.status = UPLOAD_CAP_COMPLETED
    cap.file_id = file_id
    cap.completed_at = now
    cap.updated_at = now
    cap.lease_owner = None
    cap.lease_expires_at = None
    cap.staging_sha256 = orig_digest
    cap.staging_size_bytes = size_bytes
    cap.failure_reason = None
    await db.commit()
    await db.refresh(row)
    logger.info(
        "upload_capability_completed capability_id=%s app_id=%s file_id=%s provider_id=%s size=%s",
        cap.id,
        app.id,
        row.id,
        provider.id,
        size_bytes,
    )
    return row, False
