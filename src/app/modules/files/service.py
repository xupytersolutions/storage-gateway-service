from __future__ import annotations

import hashlib
from datetime import timedelta
from typing import BinaryIO

from fastapi import UploadFile
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.constants import (
    DEDUP_REJECT,
    DEDUP_REUSE,
    RETENTION_EXPIRES_AT,
    RETENTION_IDLE,
    STATUS_ACTIVE,
    VISIBILITY_PUBLIC,
)
from app.core.errors import AppError
from app.core.logging import logger
from app.db.models import Application, FileObject, StorageProvider
from app.modules.files.selector import select_provider
from app.modules.files.storage.factory import build_storage
from app.modules.providers.service import mark_provider_health
from app.shared.ids import new_id
from app.shared.time import utc_now


def sha256_of(source: BinaryIO) -> str:
    h = hashlib.sha256()
    source.seek(0)
    for chunk in iter(lambda: source.read(64 * 1024), b""):
        h.update(chunk)
    source.seek(0)
    return h.hexdigest()


async def resolve_file_url(
    provider: StorageProvider | None,
    *,
    file_id: str,
    storage_key: str,
    visibility: str,
) -> str | None:
    if visibility == VISIBILITY_PUBLIC:
        if settings.cdn_base_url:
            return f"{settings.cdn_base_url.rstrip('/')}/{storage_key}"
        return f"{settings.api_prefix}/files/{file_id}/download"
    if not provider:
        return None
    adapter = build_storage(provider)
    return await adapter.get_url(
        key=storage_key, expires_in_seconds=settings.signed_url_ttl_seconds
    )


def _validate_retention(
    *,
    retention_mode: str,
    expires_at: object,
    idle_days: int | None,
) -> tuple[object, int | None]:
    from datetime import datetime

    now = utc_now()
    exp = expires_at if isinstance(expires_at, datetime) else None
    if retention_mode == RETENTION_EXPIRES_AT and exp is None:
        exp = now + timedelta(days=min(30, settings.max_retention_days))
    if retention_mode == RETENTION_IDLE and idle_days is None:
        idle_days = min(settings.max_idle_days, 30)
    if exp and exp > now + timedelta(days=settings.max_retention_days):
        raise AppError("VALIDATION_ERROR", message="expires_at exceeds max retention")
    if idle_days and idle_days > settings.max_idle_days:
        raise AppError("VALIDATION_ERROR", message="idle_days exceeds max")
    return exp, idle_days


async def _find_existing(db: AsyncSession, *, app_id: str, digest: str) -> FileObject | None:
    return await db.scalar(
        select(FileObject)
        .where(
            FileObject.application_id == app_id,
            FileObject.sha256 == digest,
            FileObject.status == STATUS_ACTIVE,
        )
        .order_by(FileObject.created_at.desc())
    )


def _dedupe_lock_key(app_id: str, digest: str) -> int:
    # stable 63-bit advisory lock key from app+digest
    raw = hashlib.sha256(f"{app_id}:{digest}".encode()).digest()
    return int.from_bytes(raw[:8], "big") & ((1 << 63) - 1)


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
) -> tuple[FileObject, bool, StorageProvider | None]:
    data = upload.file
    data.seek(0, 2)
    size_bytes = data.tell()
    data.seek(0)
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    if size_bytes > max_bytes:
        raise AppError(
            "FILE_TOO_LARGE", message=f"File too large. Max size is {settings.max_upload_size_mb}MB"
        )

    digest = sha256_of(data)
    if on_duplicate in {DEDUP_REUSE, DEDUP_REJECT}:
        await db.execute(
            text("SELECT pg_advisory_xact_lock(:k)"), {"k": _dedupe_lock_key(app.id, digest)}
        )
    existing = await _find_existing(db, app_id=app.id, digest=digest)
    if existing and on_duplicate in {DEDUP_REUSE, DEDUP_REJECT}:
        if on_duplicate == DEDUP_REJECT:
            raise AppError("FILE_DUPLICATE")
        provider = (
            await db.get(StorageProvider, existing.provider_id) if existing.provider_id else None
        )
        return existing, True, provider

    if visibility == VISIBILITY_PUBLIC and not app.allow_public_files:
        raise AppError("PUBLIC_FILES_DISABLED")

    exp, idle_days = _validate_retention(
        retention_mode=retention_mode, expires_at=expires_at, idle_days=idle_days
    )

    excluded: set[str] = set()
    attempts = 0
    last_error: AppError | None = None
    while True:
        attempts += 1
        try:
            provider = await select_provider(
                db, size_bytes=size_bytes, auto_switch=auto_switch, exclude_ids=excluded
            )
        except AppError as e:
            # if we already tried and failed over, surface unavailability
            if excluded and e.code in {"PROVIDER_NOT_CONFIGURED", "PROVIDER_UNAVAILABLE"}:
                raise AppError("PROVIDER_UNAVAILABLE") from e
            raise
        try:
            adapter = build_storage(provider)
        except Exception:
            logger.warning(
                "provider_build_failed provider_id=%s provider=%s auto_switch=%s attempt=%s",
                provider.id,
                provider.name,
                auto_switch,
                attempts,
            )
            await mark_provider_health(db, provider, healthy=False)
            excluded.add(provider.id)
            last_error = AppError("PROVIDER_UNAVAILABLE")
            if auto_switch:
                continue
            raise last_error from None
        key = new_id()
        data.seek(0)
        try:
            await adapter.upload(
                key=key, source=data, content_type=upload.content_type, size_bytes=size_bytes
            )
        except Exception:
            logger.warning(
                "provider_upload_failed provider_id=%s provider=%s auto_switch=%s attempt=%s",
                provider.id,
                provider.name,
                auto_switch,
                attempts,
            )
            await mark_provider_health(db, provider, healthy=False)
            excluded.add(provider.id)
            last_error = AppError("PROVIDER_UNAVAILABLE")
            if auto_switch:
                continue
            raise last_error from None

        row = FileObject(
            id=key,
            application_id=app.id,
            provider_id=provider.id,
            provider_name=provider.name,
            storage_key=key,
            filename=upload.filename or key,
            content_type=upload.content_type or "application/octet-stream",
            size_bytes=size_bytes,
            sha256=digest,
            visibility=visibility,
            status=STATUS_ACTIVE,
            retention_mode=retention_mode,
            expires_at=exp,  # type: ignore[arg-type]
            idle_days=idle_days,
            last_accessed_at=None,
            created_at=utc_now(),
        )
        db.add(row)
        try:
            await db.commit()
        except Exception:
            await db.rollback()
            try:
                await adapter.delete(key=key)
            except Exception:
                logger.exception(
                    "upload_rollback_delete_failed provider_id=%s key=%s", provider.id, key
                )
            raise
        await db.refresh(row)
        await mark_provider_health(db, provider, healthy=True)
        logger.info(
            "file_stored file_id=%s app_id=%s provider_id=%s provider=%s size=%s deduped=false",
            row.id,
            app.id,
            provider.id,
            provider.name,
            size_bytes,
        )
        return row, False, provider
