from __future__ import annotations

from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.constants import (
    ARCHIVE_NONE,
    COMPRESSION_NONE,
    UPLOAD_CAP_PENDING,
    VISIBILITY_PUBLIC,
)
from app.core.errors import AppError
from app.core.logging import logger
from app.core.security import hash_token, new_token
from app.db.models import Application, UploadCapability
from app.modules.files.common import (
    normalize_content_types,
    validate_retention,
    validate_transform,
)
from app.shared.ids import new_id
from app.shared.time import utc_now


async def create_upload_capability(
    db: AsyncSession,
    *,
    app: Application,
    created_by_api_key_id: str | None,
    filename: str,
    content_types: list[str],
    max_size_bytes: int,
    expires_in_seconds: int | None,
    visibility: str,
    on_duplicate: str,
    retention_mode: str,
    idle_days: int | None,
    compression: str = COMPRESSION_NONE,
    archive_format: str = ARCHIVE_NONE,
    bundle_mode: str | None = None,
) -> tuple[UploadCapability, str]:
    if visibility == VISIBILITY_PUBLIC and not app.allow_public_files:
        raise AppError("PUBLIC_FILES_DISABLED")
    validate_transform(
        compression=compression, archive_format=archive_format, bundle_mode=bundle_mode
    )
    max_allowed = settings.max_upload_size_mb * 1024 * 1024
    if max_size_bytes > max_allowed:
        raise AppError("VALIDATION_ERROR", message="max_size_bytes exceeds global limit")
    ttl = expires_in_seconds or settings.upload_url_default_ttl_seconds
    if ttl > settings.upload_url_max_ttl_seconds:
        raise AppError("VALIDATION_ERROR", message="expires_in_seconds exceeds maximum")
    ct = normalize_content_types(content_types)
    exp, idle_days_n = validate_retention(
        retention_mode=retention_mode, expires_at=None, idle_days=idle_days
    )
    now = utc_now()
    cap_expires = now + timedelta(seconds=ttl)
    token = new_token(32)
    cap = UploadCapability(
        id=new_id(),
        application_id=app.id,
        created_by_api_key_id=created_by_api_key_id,
        token_hash=hash_token(token),
        status=UPLOAD_CAP_PENDING,
        expires_at=cap_expires,
        max_size_bytes=max_size_bytes,
        allowed_content_types=ct,
        filename=filename.strip(),
        visibility=visibility,
        on_duplicate=on_duplicate,
        retention_mode=retention_mode,
        retention_expires_at=exp if isinstance(exp, type(now)) else None,
        idle_days=idle_days_n,
        attempts=0,
        created_at=now,
        updated_at=now,
        compression=compression,
        archive_format=archive_format,
        bundle_mode=bundle_mode,
    )
    db.add(cap)
    await db.commit()
    await db.refresh(cap)
    logger.info("upload_capability_created capability_id=%s app_id=%s", cap.id, app.id)
    return cap, token
