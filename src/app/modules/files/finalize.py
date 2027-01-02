from __future__ import annotations

from datetime import datetime

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import (
    DEDUP_REJECT,
    DEDUP_REUSE,
    STATUS_ACTIVE,
    UPLOAD_CAP_COMPLETED,
    UPLOAD_CAP_EXPIRED,
    UPLOAD_CAP_PENDING,
    UPLOAD_CAP_UPLOADING,
)
from app.core.errors import AppError
from app.db.models import Application, FileObject, StorageProvider, UploadCapability
from app.modules.files.common import (
    capability_expired,
    dedupe_lock_key,
    delete_provider_object,
    find_existing,
)
from app.modules.files.finalize_persistence import (
    build_final_file_row,
    persist_completed_capability,
)
from app.shared.time import utc_now


async def _lock_capability(db: AsyncSession, capability_id: str) -> UploadCapability:
    res = await db.execute(
        select(UploadCapability).where(UploadCapability.id == capability_id).with_for_update()
    )
    cap = res.scalar_one_or_none()
    if not cap:
        raise AppError("UPLOAD_URL_NOT_FOUND")
    return cap


async def _validate_capability_state(
    db: AsyncSession,
    *,
    cap: UploadCapability,
    lease_owner: str,
    size_bytes: int,
    now: datetime,
) -> Application:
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
    return app


async def _complete_duplicate_if_any(
    db: AsyncSession,
    *,
    cap: UploadCapability,
    app: Application,
    size_bytes: int,
    orig_digest: str,
    now: datetime,
) -> FileObject | None:
    if cap.on_duplicate in {DEDUP_REUSE, DEDUP_REJECT}:
        await db.execute(
            text("SELECT pg_advisory_xact_lock(:k)"),
            {"k": dedupe_lock_key(app.id, orig_digest)},
        )
    existing = await find_existing(db, app_id=app.id, digest=orig_digest)
    if not existing or cap.on_duplicate not in {DEDUP_REUSE, DEDUP_REJECT}:
        return None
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
    return existing


async def _require_staging_provider(
    db: AsyncSession, cap: UploadCapability
) -> tuple[StorageProvider, str]:
    if not cap.staging_provider_id or not cap.staging_storage_key:
        raise AppError("PROVIDER_UNAVAILABLE")
    storage_key = cap.staging_storage_key
    provider = await db.get(StorageProvider, cap.staging_provider_id)
    if not provider:
        raise AppError("PROVIDER_NOT_FOUND")
    return provider, storage_key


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
    cap = await _lock_capability(db, capability_id)
    if cap.status == UPLOAD_CAP_COMPLETED and cap.file_id:
        existing = await db.get(FileObject, cap.file_id)
        if existing:
            return existing, True
        raise AppError("UPLOAD_URL_CONSUMED")

    app = await _validate_capability_state(
        db,
        cap=cap,
        lease_owner=lease_owner,
        size_bytes=size_bytes,
        now=now,
    )

    orig_digest = original_sha256 or digest
    orig_size = original_size_bytes if original_size_bytes is not None else size_bytes

    duplicated = await _complete_duplicate_if_any(
        db,
        cap=cap,
        app=app,
        size_bytes=size_bytes,
        orig_digest=orig_digest,
        now=now,
    )
    if duplicated is not None:
        return duplicated, True

    provider, storage_key = await _require_staging_provider(db, cap)
    row = build_final_file_row(
        cap=cap,
        app=app,
        provider=provider,
        storage_key=storage_key,
        size_bytes=size_bytes,
        orig_digest=orig_digest,
        orig_size=orig_size,
        now=now,
    )
    await persist_completed_capability(
        db,
        cap=cap,
        app=app,
        row=row,
        provider=provider,
        size_bytes=size_bytes,
        orig_digest=orig_digest,
        now=now,
    )
    return row, False
