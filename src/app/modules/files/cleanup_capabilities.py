from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.constants import (
    UPLOAD_CAP_COMPLETED,
    UPLOAD_CAP_EXPIRED,
    UPLOAD_CAP_PENDING,
    UPLOAD_CAP_UPLOADING,
)
from app.core.logging import logger
from app.db.models import StorageProvider, UploadCapability
from app.modules.files.common import delete_provider_object
from app.modules.files.storage.factory import build_storage
from app.shared.time import utc_now


async def fail_upload_capability(
    db: AsyncSession, *, capability_id: str, lease_owner: str, reason: str
) -> None:
    now = utc_now()
    res = await db.execute(
        select(UploadCapability).where(UploadCapability.id == capability_id).with_for_update()
    )
    cap = res.scalar_one_or_none()
    if not cap:
        return
    if cap.status == UPLOAD_CAP_COMPLETED:
        return
    if cap.lease_owner != lease_owner:
        return
    stale_provider_id = cap.staging_provider_id
    stale_key = cap.staging_storage_key
    cap.status = UPLOAD_CAP_PENDING
    cap.lease_owner = None
    cap.lease_expires_at = None
    cap.failure_reason = reason[:255]
    cap.updated_at = now
    cap.staging_provider_id = None
    cap.staging_provider_name = None
    cap.staging_storage_key = None
    cap.staging_sha256 = None
    cap.staging_size_bytes = None
    await db.commit()
    await delete_provider_object(stale_provider_id, stale_key)


def _apply_cleanup_transition(cap: UploadCapability, now: datetime) -> bool:
    if cap.expires_at <= now:
        cap.status = UPLOAD_CAP_EXPIRED
        cap.lease_owner = None
        cap.lease_expires_at = None
        cap.updated_at = now
        cap.staging_storage_key = None
        cap.staging_provider_id = None
        cap.staging_provider_name = None
        return True
    if cap.lease_expires_at and cap.lease_expires_at <= now:
        cap.status = UPLOAD_CAP_PENDING
        cap.lease_owner = None
        cap.lease_expires_at = None
        cap.updated_at = now
        cap.staging_storage_key = None
        cap.staging_provider_id = None
        cap.staging_provider_name = None
        return True
    if cap.status == "failed" and cap.staging_storage_key:
        cap.staging_storage_key = None
        cap.staging_provider_id = None
        cap.staging_provider_name = None
        cap.updated_at = now
        return True
    return False


async def cleanup_upload_capabilities(db: AsyncSession) -> int:
    now = utc_now()
    # expire old caps
    res = await db.execute(
        select(UploadCapability)
        .where(
            UploadCapability.status.in_([UPLOAD_CAP_PENDING, UPLOAD_CAP_UPLOADING]),
            UploadCapability.expires_at <= now,
        )
        .limit(settings.cleanup_batch_size)
    )
    caps = list(res.scalars().all())
    # release stale leases (not expired capability) so retry can happen
    res2 = await db.execute(
        select(UploadCapability)
        .where(
            UploadCapability.status == UPLOAD_CAP_UPLOADING,
            UploadCapability.lease_expires_at.is_not(None),
            UploadCapability.lease_expires_at <= now,
            UploadCapability.expires_at > now,
        )
        .limit(settings.cleanup_batch_size)
    )
    caps.extend(list(res2.scalars().all()))
    res3 = await db.execute(
        select(UploadCapability)
        .where(
            UploadCapability.status == "failed",
            UploadCapability.staging_storage_key.is_not(None),
        )
        .limit(settings.cleanup_batch_size)
    )
    caps.extend(list(res3.scalars().all()))
    seen: set[str] = set()
    count = 0
    for cap in caps:
        if cap.id in seen:
            continue
        seen.add(cap.id)
        should_clear_staging = (
            cap.staging_provider_id
            and cap.staging_storage_key
            and cap.status != UPLOAD_CAP_COMPLETED
        )
        stale_provider_id = cap.staging_provider_id
        stale_key = cap.staging_storage_key
        if _apply_cleanup_transition(cap, now):
            count += 1
        if should_clear_staging:
            provider = (
                await db.get(StorageProvider, stale_provider_id) if stale_provider_id else None
            )
            if provider and stale_key:
                try:
                    await build_storage(provider).delete(key=stale_key)
                except Exception:
                    logger.warning("capability_staging_cleanup_failed capability_id=%s", cap.id)
    if count:
        await db.commit()
    return count
