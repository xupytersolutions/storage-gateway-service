from __future__ import annotations

from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import ARCHIVE_ZIP, STATUS_ACTIVE, UPLOAD_CAP_COMPLETED
from app.core.logging import logger
from app.db.models import Application, FileObject, StorageProvider, UploadCapability
from app.shared.ids import new_id


def build_final_file_row(
    *,
    cap: UploadCapability,
    app: Application,
    provider: StorageProvider,
    storage_key: str,
    size_bytes: int,
    orig_digest: str,
    orig_size: int,
    now: datetime,
) -> FileObject:
    file_id = new_id()
    return FileObject(
        id=file_id,
        application_id=app.id,
        provider_id=provider.id,
        provider_name=provider.name,
        storage_key=storage_key,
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


async def persist_completed_capability(
    db: AsyncSession,
    *,
    cap: UploadCapability,
    app: Application,
    row: FileObject,
    provider: StorageProvider,
    size_bytes: int,
    orig_digest: str,
    now: datetime,
) -> None:
    db.add(row)
    cap.status = UPLOAD_CAP_COMPLETED
    cap.file_id = row.id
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
