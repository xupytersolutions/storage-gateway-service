from __future__ import annotations

import hashlib
from datetime import timedelta
from typing import BinaryIO

from fastapi import UploadFile
from sqlalchemy import func, select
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
from app.db.models import Application, FileObject, StorageProvider
from app.modules.files.storage.factory import build_storage
from app.shared.ids import new_id
from app.shared.time import utc_now


def sha256_of(source: BinaryIO) -> str:
    h = hashlib.sha256()
    source.seek(0)
    for chunk in iter(lambda: source.read(64 * 1024), b""):
        h.update(chunk)
    source.seek(0)
    return h.hexdigest()


async def provider_used_bytes(db: AsyncSession, provider_id: str) -> int:
    res = await db.execute(
        select(func.coalesce(func.sum(FileObject.size_bytes), 0)).where(
            FileObject.provider_id == provider_id, FileObject.status == STATUS_ACTIVE
        )
    )
    return int(res.scalar_one() or 0)


async def pick_provider(db: AsyncSession, *, size_bytes: int) -> StorageProvider:
    res = await db.execute(
        select(StorageProvider)
        .where(StorageProvider.enabled.is_(True))
        .order_by(StorageProvider.priority.asc(), StorageProvider.created_at.asc())
    )
    providers = list(res.scalars().all())
    if not providers:
        raise AppError("PROVIDER_NOT_CONFIGURED")
    quota_blocked = False
    for p in providers:
        if p.max_file_size_bytes is not None and size_bytes > p.max_file_size_bytes:
            continue
        used = await provider_used_bytes(db, p.id)
        if p.max_total_bytes is not None and used + size_bytes > p.max_total_bytes:
            quota_blocked = True
            continue
        return p
    if quota_blocked:
        raise AppError("PROVIDER_QUOTA_EXCEEDED")
    raise AppError("FILE_TOO_LARGE")


async def resolve_file_url(provider: StorageProvider | None, key: str) -> str | None:
    if settings.cdn_base_url:
        return f"{settings.cdn_base_url.rstrip('/')}/{key}"
    if not provider:
        return None
    adapter = build_storage(provider)
    return await adapter.get_url(key=key, expires_in_seconds=settings.signed_url_ttl_seconds)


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
    existing = await db.scalar(
        select(FileObject)
        .where(
            FileObject.application_id == app.id,
            FileObject.sha256 == digest,
            FileObject.status == STATUS_ACTIVE,
        )
        .order_by(FileObject.created_at.desc())
    )
    if existing and on_duplicate in {DEDUP_REUSE, DEDUP_REJECT}:
        if on_duplicate == DEDUP_REJECT:
            raise AppError("FILE_DUPLICATE")
        provider = (
            await db.get(StorageProvider, existing.provider_id) if existing.provider_id else None
        )
        return existing, True, provider

    if visibility == VISIBILITY_PUBLIC and not app.allow_public_files:
        raise AppError("PUBLIC_FILES_DISABLED")

    errors: list[str] = []
    res = await db.execute(
        select(StorageProvider)
        .where(StorageProvider.enabled.is_(True))
        .order_by(StorageProvider.priority.asc(), StorageProvider.created_at.asc())
    )
    providers = list(res.scalars().all())
    if not providers:
        raise AppError("PROVIDER_NOT_CONFIGURED")

    # compute expiry
    now = utc_now()
    from datetime import datetime

    exp = expires_at if isinstance(expires_at, datetime) else None
    if retention_mode == RETENTION_EXPIRES_AT and exp is None:
        exp = now + timedelta(days=min(30, settings.max_retention_days))
    if retention_mode == RETENTION_IDLE and idle_days is None:
        idle_days = min(settings.max_idle_days, 30)
    if exp and exp > now + timedelta(days=settings.max_retention_days):
        raise AppError("VALIDATION_ERROR", message="expires_at exceeds max retention")
    if idle_days and idle_days > settings.max_idle_days:
        raise AppError("VALIDATION_ERROR", message="idle_days exceeds max")

    for idx, provider in enumerate(providers):
        if provider.max_file_size_bytes is not None and size_bytes > provider.max_file_size_bytes:
            continue
        used = await provider_used_bytes(db, provider.id)
        if provider.max_total_bytes is not None and used + size_bytes > provider.max_total_bytes:
            errors.append(f"{provider.name}:quota")
            continue
        adapter = build_storage(provider)
        key = new_id()
        data.seek(0)
        try:
            await adapter.upload(
                key=key, source=data, content_type=upload.content_type, size_bytes=size_bytes
            )
        except Exception as e:
            errors.append(f"{provider.name}:upload")
            if auto_switch and idx < len(providers) - 1:
                continue
            raise AppError("PROVIDER_UNAVAILABLE", message=f"Upload failed: {e}") from e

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
            expires_at=exp,
            idle_days=idle_days,
            last_accessed_at=None,
            created_at=now,
        )
        db.add(row)
        try:
            await db.commit()
        except Exception:
            await db.rollback()
            try:
                await adapter.delete(key=key)
            except Exception:
                pass
            raise
        await db.refresh(row)
        return row, False, provider

    if any(e.endswith(":quota") for e in errors):
        raise AppError("PROVIDER_QUOTA_EXCEEDED")
    raise AppError("PROVIDER_UNAVAILABLE")
