from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.constants import (
    STATUS_ACTIVE,
    UPLOAD_CAP_COMPLETED,
    UPLOAD_CAP_EXPIRED,
    UPLOAD_CAP_UPLOADING,
)
from app.core.errors import AppError
from app.core.logging import logger
from app.core.security import hash_token
from app.db.models import Application, StorageProvider, UploadCapability
from app.db.session import SessionLocal
from app.modules.files.common import capability_expired
from app.modules.files.selector import select_provider
from app.modules.files.storage.factory import build_storage
from app.shared.ids import new_id
from app.shared.time import utc_now


async def acquire_upload_lease(
    db: AsyncSession, *, token: str, content_type: str | None, content_length: int | None
) -> tuple[UploadCapability, StorageProvider]:
    token_hash = hash_token(token)
    now = utc_now()
    res = await db.execute(
        select(UploadCapability).where(UploadCapability.token_hash == token_hash).with_for_update()
    )
    cap = res.scalar_one_or_none()
    if not cap:
        raise AppError("UPLOAD_URL_NOT_FOUND")
    if cap.status == UPLOAD_CAP_COMPLETED or cap.status == "failed":
        raise AppError("UPLOAD_URL_CONSUMED")
    if cap.status == UPLOAD_CAP_EXPIRED or capability_expired(cap):
        cap.status = UPLOAD_CAP_EXPIRED
        cap.updated_at = now
        await db.commit()
        raise AppError("UPLOAD_URL_EXPIRED")
    if cap.lease_expires_at and cap.lease_expires_at > now and cap.status == UPLOAD_CAP_UPLOADING:
        raise AppError("UPLOAD_URL_BUSY")
    ct = (content_type or "").strip().lower()
    allowed = {c.lower() for c in (cap.allowed_content_types or [])}
    if not ct or ct not in allowed:
        raise AppError("UPLOAD_CONTENT_TYPE_NOT_ALLOWED")
    if content_length is not None and content_length > cap.max_size_bytes:
        raise AppError("FILE_TOO_LARGE", message="File exceeds capability max size")
    if content_length is not None and content_length > settings.max_upload_size_mb * 1024 * 1024:
        raise AppError("FILE_TOO_LARGE")

    stale_provider_id = cap.staging_provider_id
    stale_key = cap.staging_storage_key

    app = await db.get(Application, cap.application_id)
    if not app or app.status != STATUS_ACTIVE:
        raise AppError("APPLICATION_DISABLED")

    provider = await select_provider(
        db, size_bytes=cap.max_size_bytes, auto_switch=True, exclude_ids=set()
    )
    lease_owner = new_id()
    staging_key = f"uploads/{cap.id}/{lease_owner}"
    cap.status = UPLOAD_CAP_UPLOADING
    cap.lease_owner = lease_owner
    cap.lease_expires_at = now + timedelta(seconds=settings.upload_url_lease_seconds)
    cap.attempts = (cap.attempts or 0) + 1
    cap.updated_at = now
    cap.failure_reason = None
    cap.staging_provider_id = provider.id
    cap.staging_provider_name = provider.name
    cap.staging_storage_key = staging_key
    cap.staging_content_type = ct
    cap.staging_size_bytes = None
    cap.staging_sha256 = None
    await db.commit()
    await db.refresh(cap)

    if (
        stale_provider_id
        and stale_key
        and (stale_provider_id != provider.id or stale_key != staging_key)
    ):
        async with SessionLocal() as db2:
            p = await db2.get(StorageProvider, stale_provider_id)
            if p:
                try:
                    await build_storage(p).delete(key=stale_key)
                except Exception:
                    logger.warning("staging_cleanup_failed capability_id=%s", cap.id)
    return cap, provider
