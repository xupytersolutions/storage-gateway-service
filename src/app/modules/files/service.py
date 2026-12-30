from __future__ import annotations

import asyncio
import hashlib
import os
import tempfile
from datetime import timedelta
from typing import IO, BinaryIO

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
    UPLOAD_CAP_COMPLETED,
    UPLOAD_CAP_EXPIRED,
    UPLOAD_CAP_PENDING,
    UPLOAD_CAP_UPLOADING,
    VISIBILITY_PUBLIC,
)
from app.core.errors import AppError
from app.core.logging import logger
from app.core.security import hash_token, new_token
from app.db.models import Application, FileObject, StorageProvider, UploadCapability
from app.db.session import SessionLocal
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


def _normalize_content_types(values: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in values:
        v = raw.strip().lower()
        if not v or "/" not in v or " " in v:
            raise AppError("VALIDATION_ERROR", message=f"Invalid content type: {raw!r}")
        if v not in seen:
            seen.add(v)
            out.append(v)
    if not out:
        raise AppError("VALIDATION_ERROR", message="content_types is required")
    if len(out) > settings.upload_url_max_content_types:
        raise AppError("VALIDATION_ERROR", message="Too many content_types")
    return out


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
) -> tuple[UploadCapability, str]:
    if visibility == VISIBILITY_PUBLIC and not app.allow_public_files:
        raise AppError("PUBLIC_FILES_DISABLED")
    max_allowed = settings.max_upload_size_mb * 1024 * 1024
    if max_size_bytes > max_allowed:
        raise AppError("VALIDATION_ERROR", message="max_size_bytes exceeds global limit")
    ttl = expires_in_seconds or settings.upload_url_default_ttl_seconds
    if ttl > settings.upload_url_max_ttl_seconds:
        raise AppError("VALIDATION_ERROR", message="expires_in_seconds exceeds maximum")
    ct = _normalize_content_types(content_types)
    exp, idle_days_n = _validate_retention(
        retention_mode=retention_mode, expires_at=None, idle_days=idle_days
    )
    # for capability creation, expiry is the capability TTL; retention expiry handled at finalize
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
    )
    db.add(cap)
    await db.commit()
    await db.refresh(cap)
    logger.info("upload_capability_created capability_id=%s app_id=%s", cap.id, app.id)
    return cap, token


def _capability_expired(cap: UploadCapability) -> bool:
    return cap.expires_at <= utc_now()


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
    if cap.status == UPLOAD_CAP_EXPIRED or _capability_expired(cap):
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


def _spool_upload_to_temp(source: IO[bytes], *, max_bytes: int) -> tuple[str, int, str]:
    h = hashlib.sha256()
    size = 0
    fd, path = tempfile.mkstemp(prefix="sg-upload-")
    try:
        with os.fdopen(fd, "wb") as tmp:
            while True:
                chunk = source.read(64 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise AppError("FILE_TOO_LARGE", message="File exceeds max allowed size")
                h.update(chunk)
                tmp.write(chunk)
    except Exception:
        try:
            os.remove(path)
        except OSError:
            pass
        raise
    return path, size, h.hexdigest()


async def store_staged_upload(
    db: AsyncSession,
    *,
    cap: UploadCapability,
    provider: StorageProvider,
    source: IO[bytes],
) -> tuple[int, str]:
    max_bytes = min(cap.max_size_bytes, settings.max_upload_size_mb * 1024 * 1024)
    path, size, digest = await asyncio.to_thread(_spool_upload_to_temp, source, max_bytes=max_bytes)
    try:
        adapter = build_storage(provider)
        with open(path, "rb") as f:
            await adapter.upload(
                key=cap.staging_storage_key or f"uploads/{cap.id}/staged",
                source=f,
                content_type=cap.staging_content_type,
                size_bytes=size,
            )
        await mark_provider_health(db, provider, healthy=True)
        return size, digest
    except AppError:
        raise
    except Exception as e:
        await mark_provider_health(db, provider, healthy=False)
        try:
            await build_storage(provider).delete(key=cap.staging_storage_key or "")
        except Exception:
            logger.warning("staging_upload_delete_failed capability_id=%s", cap.id)
        raise AppError("PROVIDER_UNAVAILABLE", message=f"Storage upload failed: {e}") from e
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


async def _delete_provider_object(provider_id: str | None, key: str | None) -> None:
    if not provider_id or not key:
        return
    async with SessionLocal() as db2:
        provider = await db2.get(StorageProvider, provider_id)
        if not provider:
            return
        try:
            await build_storage(provider).delete(key=key)
        except Exception:
            logger.warning("staging_object_delete_failed provider_id=%s key=%s", provider_id, key)


async def finalize_upload_capability(
    db: AsyncSession,
    *,
    capability_id: str,
    lease_owner: str,
    size_bytes: int,
    digest: str,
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
    if _capability_expired(cap):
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

    if cap.on_duplicate in {DEDUP_REUSE, DEDUP_REJECT}:
        await db.execute(
            text("SELECT pg_advisory_xact_lock(:k)"), {"k": _dedupe_lock_key(app.id, digest)}
        )
    existing = await _find_existing(db, app_id=app.id, digest=digest)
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
            await _delete_provider_object(stale_provider_id, stale_key)
            raise AppError("FILE_DUPLICATE")
        stale_provider_id = cap.staging_provider_id
        stale_key = cap.staging_storage_key
        cap.status = UPLOAD_CAP_COMPLETED
        cap.file_id = existing.id
        cap.completed_at = now
        cap.updated_at = now
        cap.lease_owner = None
        cap.lease_expires_at = None
        cap.staging_sha256 = digest
        cap.staging_size_bytes = size_bytes
        cap.staging_provider_id = None
        cap.staging_provider_name = None
        cap.staging_storage_key = None
        cap.failure_reason = None
        await db.commit()
        await _delete_provider_object(stale_provider_id, stale_key)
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
        sha256=digest,
        visibility=cap.visibility,
        status=STATUS_ACTIVE,
        retention_mode=cap.retention_mode,
        expires_at=cap.retention_expires_at,
        idle_days=cap.idle_days,
        last_accessed_at=None,
        created_at=now,
    )
    db.add(row)
    cap.status = UPLOAD_CAP_COMPLETED
    cap.file_id = file_id
    cap.completed_at = now
    cap.updated_at = now
    cap.lease_owner = None
    cap.lease_expires_at = None
    cap.staging_sha256 = digest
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
    await _delete_provider_object(stale_provider_id, stale_key)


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
        if cap.expires_at <= now:
            cap.status = UPLOAD_CAP_EXPIRED
            cap.lease_owner = None
            cap.lease_expires_at = None
            cap.updated_at = now
            cap.staging_storage_key = None
            cap.staging_provider_id = None
            cap.staging_provider_name = None
            count += 1
        elif cap.lease_expires_at and cap.lease_expires_at <= now:
            cap.status = UPLOAD_CAP_PENDING
            cap.lease_owner = None
            cap.lease_expires_at = None
            cap.updated_at = now
            cap.staging_storage_key = None
            cap.staging_provider_id = None
            cap.staging_provider_name = None
            count += 1
        elif cap.status == "failed" and stale_key:
            cap.staging_storage_key = None
            cap.staging_provider_id = None
            cap.staging_provider_name = None
            cap.updated_at = now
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
