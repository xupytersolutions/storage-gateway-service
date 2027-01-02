from __future__ import annotations

import hashlib
from datetime import datetime, timedelta
from typing import BinaryIO

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.constants import (
    ARCHIVE_NONE,
    ARCHIVE_ZIP,
    COMPRESSION_GZIP,
    COMPRESSION_NONE,
    COMPRESSION_ZSTD,
    DEDUP_REJECT,
    DEDUP_REUSE,
    RETENTION_EXPIRES_AT,
    RETENTION_IDLE,
    STATUS_ACTIVE,
    VISIBILITY_PUBLIC,
    ZIP_STORE_ARCHIVE,
    ZIP_STORE_EACH,
)
from app.core.errors import AppError
from app.core.logging import logger
from app.db.models import Application, FileObject, StorageProvider, UploadCapability
from app.db.session import SessionLocal
from app.modules.files.storage.factory import build_storage
from app.shared.time import utc_now


def sha256_of(source: BinaryIO) -> str:
    digest = hashlib.sha256()
    source.seek(0)
    for chunk in iter(lambda: source.read(64 * 1024), b""):
        digest.update(chunk)
    source.seek(0)
    return digest.hexdigest()


async def resolve_file_url(
    provider: StorageProvider | None,
    *,
    file_id: str,
    storage_key: str,
    visibility: str,
    force_gateway: bool = False,
) -> str | None:
    if visibility == VISIBILITY_PUBLIC:
        if settings.cdn_base_url and not force_gateway:
            return f"{settings.cdn_base_url.rstrip('/')}/{storage_key}"
        return f"{settings.api_prefix}/files/{file_id}/download"
    if not provider:
        return None
    if force_gateway:
        return f"{settings.api_prefix}/files/{file_id}/download"
    adapter = build_storage(provider)
    return await adapter.get_url(
        key=storage_key, expires_in_seconds=settings.signed_url_ttl_seconds
    )


def validate_retention(
    *,
    retention_mode: str,
    expires_at: object,
    idle_days: int | None,
) -> tuple[object, int | None]:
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


async def find_existing(db: AsyncSession, *, app_id: str, digest: str) -> FileObject | None:
    return await db.scalar(
        select(FileObject)
        .where(
            FileObject.application_id == app_id,
            FileObject.sha256 == digest,
            FileObject.status == STATUS_ACTIVE,
        )
        .order_by(FileObject.created_at.desc())
    )


def dedupe_lock_key(app_id: str, digest: str) -> int:
    raw = hashlib.sha256(f"{app_id}:{digest}".encode()).digest()
    return int.from_bytes(raw[:8], "big") & ((1 << 63) - 1)


def validate_transform(*, compression: str, archive_format: str, bundle_mode: str | None) -> None:
    if compression not in {COMPRESSION_NONE, COMPRESSION_GZIP, COMPRESSION_ZSTD}:
        raise AppError("VALIDATION_ERROR", message=f"Unsupported compression: {compression}")
    if archive_format not in {ARCHIVE_NONE, ARCHIVE_ZIP}:
        raise AppError("VALIDATION_ERROR", message=f"Unsupported archive_format: {archive_format}")
    if bundle_mode and bundle_mode not in {ZIP_STORE_ARCHIVE, ZIP_STORE_EACH}:
        raise AppError("VALIDATION_ERROR", message=f"Unsupported bundle_mode: {bundle_mode}")
    if archive_format == ARCHIVE_NONE and bundle_mode is not None:
        raise AppError("VALIDATION_ERROR", message="bundle_mode requires archive_format=zip")
    if archive_format == ARCHIVE_ZIP and bundle_mode is None:
        raise AppError(
            "VALIDATION_ERROR", message="bundle_mode is required when archive_format=zip"
        )


def compression_for_storage(*, compression: str | None, compress_requested: bool) -> str:
    value = (compression or "").strip().lower()
    if not value or value == COMPRESSION_NONE:
        return COMPRESSION_ZSTD if compress_requested else COMPRESSION_NONE
    if value not in {COMPRESSION_NONE, COMPRESSION_GZIP, COMPRESSION_ZSTD}:
        raise AppError("VALIDATION_ERROR", message=f"Unsupported compression: {compression}")
    return value


def normalize_content_types(values: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in values:
        value = raw.strip().lower()
        if not value or "/" not in value or " " in value:
            raise AppError("VALIDATION_ERROR", message=f"Invalid content type: {raw!r}")
        if value not in seen:
            seen.add(value)
            out.append(value)
    if not out:
        raise AppError("VALIDATION_ERROR", message="content_types is required")
    if len(out) > settings.upload_url_max_content_types:
        raise AppError("VALIDATION_ERROR", message="Too many content_types")
    return out


def capability_expired(cap: UploadCapability) -> bool:
    return cap.expires_at <= utc_now()


async def delete_provider_object(provider_id: str | None, key: str | None) -> None:
    if not provider_id or not key:
        return
    async with SessionLocal() as db:
        provider = await db.get(StorageProvider, provider_id)
        if not provider:
            return
        try:
            await build_storage(provider).delete(key=key)
        except Exception:
            logger.warning("staging_object_delete_failed provider_id=%s key=%s", provider_id, key)


def is_duplicate_mode(on_duplicate: str) -> bool:
    return on_duplicate in {DEDUP_REUSE, DEDUP_REJECT}


def public_visibility_allowed(app: Application, visibility: str) -> bool:
    if visibility == VISIBILITY_PUBLIC and not app.allow_public_files:
        raise AppError("PUBLIC_FILES_DISABLED")
    return True
