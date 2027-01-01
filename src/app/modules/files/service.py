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
    UPLOAD_CAP_COMPLETED,
    UPLOAD_CAP_EXPIRED,
    UPLOAD_CAP_PENDING,
    UPLOAD_CAP_UPLOADING,
    VISIBILITY_PUBLIC,
    ZIP_STORE_ARCHIVE,
    ZIP_STORE_EACH,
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


def _validate_transform(*, compression: str, archive_format: str, bundle_mode: str | None) -> None:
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


def _compression_for_storage(*, compression: str | None, compress_requested: bool) -> str:
    v = (compression or "").strip().lower()
    if not v or v == COMPRESSION_NONE:
        return COMPRESSION_ZSTD if compress_requested else COMPRESSION_NONE
    if v not in {COMPRESSION_NONE, COMPRESSION_GZIP, COMPRESSION_ZSTD}:
        raise AppError("VALIDATION_ERROR", message=f"Unsupported compression: {compression}")
    return v


async def store_files_as_zip_archive(
    db: AsyncSession,
    *,
    app: Application,
    uploads: list[UploadFile],
    visibility: str,
    on_duplicate: str,
    auto_switch: bool,
    retention_mode: str,
    expires_at: object,
    idle_days: int | None,
    archive_name: str = "bundle.zip",
) -> tuple[FileObject, bool, StorageProvider | None]:
    if visibility == VISIBILITY_PUBLIC and not app.allow_public_files:
        raise AppError("PUBLIC_FILES_DISABLED")
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    from app.modules.files.transform import (
        build_zip,
        make_temp_path,
        prepare_stored_blob,
        spool_to_temp,
    )

    temp_paths: list[str] = []
    members: list[tuple[str, str]] = []
    total_original = 0
    h = hashlib.sha256()
    try:
        for up in uploads:
            up.file.seek(0)
            p, sz, dig = await asyncio.to_thread(spool_to_temp, up.file, max_bytes=max_bytes)
            temp_paths.append(p)
            total_original += sz
            if total_original > max_bytes:
                raise AppError("FILE_TOO_LARGE", message="Archive contents exceed max allowed size")
            h.update(dig.encode())
            arcname = os.path.basename(up.filename or f"file-{len(members) + 1}")
            members.append((arcname, p))
        original_sha = h.hexdigest()
        zip_path = make_temp_path("sg-zip-")
        temp_paths.append(zip_path)
        await asyncio.to_thread(build_zip, members, zip_path)
        blob = await asyncio.to_thread(
            prepare_stored_blob,
            zip_path,
            compression=COMPRESSION_NONE,
            original_sha256=original_sha,
            original_size=total_original,
        )
        try:
            if on_duplicate in {DEDUP_REUSE, DEDUP_REJECT}:
                await db.execute(
                    text("SELECT pg_advisory_xact_lock(:k)"),
                    {"k": _dedupe_lock_key(app.id, original_sha)},
                )
            existing = await _find_existing(db, app_id=app.id, digest=original_sha)
            if existing and on_duplicate in {DEDUP_REUSE, DEDUP_REJECT}:
                if on_duplicate == DEDUP_REJECT:
                    raise AppError("FILE_DUPLICATE")
                provider = (
                    await db.get(StorageProvider, existing.provider_id)
                    if existing.provider_id
                    else None
                )
                return existing, True, provider

            exp, idle_days_n = _validate_retention(
                retention_mode=retention_mode, expires_at=expires_at, idle_days=idle_days
            )
            excluded: set[str] = set()
            last_error: AppError | None = None
            while True:
                try:
                    provider = await select_provider(
                        db,
                        size_bytes=blob.stored_size,
                        auto_switch=auto_switch,
                        exclude_ids=excluded,
                    )
                except AppError as e:
                    if excluded and e.code in {"PROVIDER_NOT_CONFIGURED", "PROVIDER_UNAVAILABLE"}:
                        raise AppError("PROVIDER_UNAVAILABLE") from e
                    raise
                try:
                    adapter = build_storage(provider)
                except Exception:
                    await mark_provider_health(db, provider, healthy=False)
                    excluded.add(provider.id)
                    last_error = AppError("PROVIDER_UNAVAILABLE")
                    if auto_switch:
                        continue
                    raise last_error from None
                key = new_id()
                try:
                    with open(blob.path, "rb") as sf:
                        await adapter.upload(
                            key=key,
                            source=sf,
                            content_type="application/zip",
                            size_bytes=blob.stored_size,
                        )
                except Exception:
                    await mark_provider_health(db, provider, healthy=False)
                    excluded.add(provider.id)
                    last_error = AppError("PROVIDER_UNAVAILABLE")
                    if auto_switch:
                        continue
                    raise last_error from None
                name = (
                    archive_name if archive_name.lower().endswith(".zip") else f"{archive_name}.zip"
                )
                row = FileObject(
                    id=key,
                    application_id=app.id,
                    provider_id=provider.id,
                    provider_name=provider.name,
                    storage_key=key,
                    filename=name,
                    content_type="application/zip",
                    size_bytes=blob.stored_size,
                    sha256=original_sha,
                    visibility=visibility,
                    status=STATUS_ACTIVE,
                    retention_mode=retention_mode,
                    expires_at=exp,
                    idle_days=idle_days_n,  # type: ignore[arg-type]
                    last_accessed_at=None,
                    created_at=utc_now(),
                    compression=COMPRESSION_NONE,
                    original_size_bytes=total_original,
                    original_sha256=original_sha,
                    is_archive=True,
                    archive_format=ARCHIVE_ZIP,
                    bundle_mode=ZIP_STORE_ARCHIVE,
                    original_filename=name,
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
                return row, False, provider
        finally:
            if blob.path != zip_path:
                try:
                    os.remove(blob.path)
                except OSError:
                    pass
    finally:
        for p in temp_paths:
            try:
                os.remove(p)
            except OSError:
                pass


async def store_zip_entries_as_files(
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
    compression: str = COMPRESSION_NONE,
    compress_requested: bool = False,
) -> list[tuple[FileObject, bool, StorageProvider | None]]:
    compression = _compression_for_storage(
        compression=compression, compress_requested=compress_requested
    )
    if visibility == VISIBILITY_PUBLIC and not app.allow_public_files:
        raise AppError("PUBLIC_FILES_DISABLED")
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    from app.modules.files.transform import prepare_stored_blob, safe_extract_zip, spool_to_temp

    upload.file.seek(0)
    zip_path, _, _ = await asyncio.to_thread(spool_to_temp, upload.file, max_bytes=max_bytes)
    results: list[tuple[FileObject, bool, StorageProvider | None]] = []
    extracted: list[tuple[str, str, int]] = []
    try:
        extracted = await asyncio.to_thread(
            safe_extract_zip, zip_path, max_total_bytes=max_bytes, max_entry_bytes=max_bytes
        )
        if not extracted:
            raise AppError("VALIDATION_ERROR", message="Zip archive is empty")
        for arcname, entry_path, entry_size in extracted:
            # hash original entry bytes
            def _hash(p: str) -> str:
                h = hashlib.sha256()
                with open(p, "rb") as f:
                    for ch in iter(lambda: f.read(64 * 1024), b""):
                        h.update(ch)
                return h.hexdigest()

            original_sha = await asyncio.to_thread(_hash, entry_path)
            blob = await asyncio.to_thread(
                prepare_stored_blob,
                entry_path,
                compression=compression,
                original_sha256=original_sha,
                original_size=entry_size,
            )
            try:
                if on_duplicate in {DEDUP_REUSE, DEDUP_REJECT}:
                    await db.execute(
                        text("SELECT pg_advisory_xact_lock(:k)"),
                        {"k": _dedupe_lock_key(app.id, original_sha)},
                    )
                existing = await _find_existing(db, app_id=app.id, digest=original_sha)
                if existing and on_duplicate in {DEDUP_REUSE, DEDUP_REJECT}:
                    if on_duplicate == DEDUP_REJECT:
                        raise AppError("FILE_DUPLICATE")
                    provider = (
                        await db.get(StorageProvider, existing.provider_id)
                        if existing.provider_id
                        else None
                    )
                    results.append((existing, True, provider))
                    continue

                exp, idle_days_n = _validate_retention(
                    retention_mode=retention_mode, expires_at=expires_at, idle_days=idle_days
                )
                excluded: set[str] = set()
                last_error: AppError | None = None
                stored = False
                while not stored:
                    try:
                        provider = await select_provider(
                            db,
                            size_bytes=blob.stored_size,
                            auto_switch=auto_switch,
                            exclude_ids=excluded,
                        )
                    except AppError as e:
                        if excluded and e.code in {
                            "PROVIDER_NOT_CONFIGURED",
                            "PROVIDER_UNAVAILABLE",
                        }:
                            raise AppError("PROVIDER_UNAVAILABLE") from e
                        raise
                    try:
                        adapter = build_storage(provider)
                    except Exception:
                        await mark_provider_health(db, provider, healthy=False)
                        excluded.add(provider.id)
                        last_error = AppError("PROVIDER_UNAVAILABLE")
                        if auto_switch:
                            continue
                        raise last_error from None
                    key = new_id()
                    try:
                        with open(blob.path, "rb") as sf:
                            await adapter.upload(
                                key=key,
                                source=sf,
                                content_type="application/octet-stream",
                                size_bytes=blob.stored_size,
                            )
                    except Exception:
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
                        filename=os.path.basename(arcname) or key,
                        content_type="application/octet-stream",
                        size_bytes=blob.stored_size,
                        sha256=original_sha,
                        visibility=visibility,
                        status=STATUS_ACTIVE,
                        retention_mode=retention_mode,
                        expires_at=exp,
                        idle_days=idle_days_n,  # type: ignore[arg-type]
                        last_accessed_at=None,
                        created_at=utc_now(),
                        compression=compression,
                        original_size_bytes=entry_size,
                        original_sha256=original_sha,
                        is_archive=False,
                        archive_format=None,
                        bundle_mode=None,
                        original_filename=os.path.basename(arcname) or key,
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
                                "upload_rollback_delete_failed provider_id=%s key=%s",
                                provider.id,
                                key,
                            )
                        raise
                    await db.refresh(row)
                    await mark_provider_health(db, provider, healthy=True)
                    results.append((row, False, provider))
                    stored = True
            finally:
                if blob.path != entry_path:
                    try:
                        os.remove(blob.path)
                    except OSError:
                        pass
        return results
    finally:
        try:
            os.remove(zip_path)
        except OSError:
            pass
        for _, p, _ in extracted:
            try:
                os.remove(p)
            except OSError:
                pass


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
    compression: str = COMPRESSION_NONE,
    compress_requested: bool = False,
    archive_format: str = ARCHIVE_NONE,
    bundle_mode: str | None = None,
) -> tuple[FileObject, bool, StorageProvider | None]:
    compression = _compression_for_storage(
        compression=compression, compress_requested=compress_requested
    )
    _validate_transform(
        compression=compression, archive_format=archive_format, bundle_mode=bundle_mode
    )

    data = upload.file
    data.seek(0)
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    from app.modules.files.transform import prepare_stored_blob, spool_to_temp

    raw_path, original_size, original_sha256 = await asyncio.to_thread(
        spool_to_temp, data, max_bytes=max_bytes
    )

    try:
        if visibility == VISIBILITY_PUBLIC and not app.allow_public_files:
            raise AppError("PUBLIC_FILES_DISABLED")
        exp, idle_days_n = _validate_retention(
            retention_mode=retention_mode, expires_at=expires_at, idle_days=idle_days
        )

        is_archive = False
        archive_fmt: str | None = None
        bmode: str | None = None
        final_source_path = raw_path
        final_name = upload.filename or "file"
        final_content_type = upload.content_type or "application/octet-stream"
        final_original_size = original_size
        final_original_sha256 = original_sha256
        final_compression = compression

        if archive_format == ARCHIVE_ZIP and bundle_mode == ZIP_STORE_ARCHIVE:
            if compression != COMPRESSION_NONE:
                raise AppError(
                    "VALIDATION_ERROR",
                    message="Use compression for file content or archive_format=zip as container, not both",
                )
            from app.modules.files.transform import build_zip, make_temp_path

            zip_path = make_temp_path("sg-zip-")
            arcname = os.path.basename(final_name) or "file"
            await asyncio.to_thread(build_zip, [(arcname, raw_path)], zip_path)
            final_source_path = zip_path
            is_archive = True
            archive_fmt = ARCHIVE_ZIP
            bmode = ZIP_STORE_ARCHIVE
            final_name = final_name if final_name.lower().endswith(".zip") else f"{final_name}.zip"
            final_content_type = "application/zip"
            final_compression = COMPRESSION_NONE
        elif archive_format == ARCHIVE_ZIP and bundle_mode == ZIP_STORE_EACH:
            raise AppError(
                "VALIDATION_ERROR",
                message="bundle_mode=each requires a zip upload containing multiple files",
            )

        blob = await asyncio.to_thread(
            prepare_stored_blob,
            final_source_path,
            compression=final_compression,
            original_sha256=final_original_sha256,
            original_size=final_original_size,
        )
        try:
            if on_duplicate in {DEDUP_REUSE, DEDUP_REJECT}:
                await db.execute(
                    text("SELECT pg_advisory_xact_lock(:k)"),
                    {"k": _dedupe_lock_key(app.id, final_original_sha256)},
                )
            existing = await _find_existing(db, app_id=app.id, digest=final_original_sha256)
            if existing and on_duplicate in {DEDUP_REUSE, DEDUP_REJECT}:
                if on_duplicate == DEDUP_REJECT:
                    raise AppError("FILE_DUPLICATE")
                provider = (
                    await db.get(StorageProvider, existing.provider_id)
                    if existing.provider_id
                    else None
                )
                return existing, True, provider

            excluded: set[str] = set()
            last_error: AppError | None = None
            while True:
                try:
                    provider = await select_provider(
                        db,
                        size_bytes=blob.stored_size,
                        auto_switch=auto_switch,
                        exclude_ids=excluded,
                    )
                except AppError as e:
                    if excluded and e.code in {"PROVIDER_NOT_CONFIGURED", "PROVIDER_UNAVAILABLE"}:
                        raise AppError("PROVIDER_UNAVAILABLE") from e
                    raise
                try:
                    adapter = build_storage(provider)
                except Exception:
                    await mark_provider_health(db, provider, healthy=False)
                    excluded.add(provider.id)
                    last_error = AppError("PROVIDER_UNAVAILABLE")
                    if auto_switch:
                        continue
                    raise last_error from None
                key = new_id()
                try:
                    with open(blob.path, "rb") as sf:
                        await adapter.upload(
                            key=key,
                            source=sf,
                            content_type=final_content_type,
                            size_bytes=blob.stored_size,
                        )
                except Exception:
                    logger.warning(
                        "provider_upload_failed provider_id=%s provider=%s auto_switch=%s",
                        provider.id,
                        provider.name,
                        auto_switch,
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
                    filename=final_name,
                    content_type=final_content_type,
                    size_bytes=blob.stored_size,
                    sha256=final_original_sha256,
                    visibility=visibility,
                    status=STATUS_ACTIVE,
                    retention_mode=retention_mode,
                    expires_at=exp,  # type: ignore[arg-type]
                    idle_days=idle_days_n,
                    last_accessed_at=None,
                    created_at=utc_now(),
                    compression=final_compression,
                    original_size_bytes=final_original_size,
                    original_sha256=final_original_sha256,
                    is_archive=is_archive,
                    archive_format=archive_fmt,
                    bundle_mode=bmode,
                    original_filename=upload.filename or final_name,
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
                    "file_stored file_id=%s app_id=%s provider_id=%s size=%s original_size=%s compression=%s archive=%s",
                    row.id,
                    app.id,
                    provider.id,
                    blob.stored_size,
                    final_original_size,
                    final_compression,
                    archive_fmt,
                )
                return row, False, provider
        finally:
            if blob.path != raw_path and blob.path != final_source_path:
                try:
                    os.remove(blob.path)
                except OSError:
                    pass
            if final_source_path != raw_path:
                try:
                    os.remove(final_source_path)
                except OSError:
                    pass
    finally:
        try:
            os.remove(raw_path)
        except OSError:
            pass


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
    compression: str = COMPRESSION_NONE,
    archive_format: str = ARCHIVE_NONE,
    bundle_mode: str | None = None,
) -> tuple[UploadCapability, str]:
    if visibility == VISIBILITY_PUBLIC and not app.allow_public_files:
        raise AppError("PUBLIC_FILES_DISABLED")
    _validate_transform(
        compression=compression, archive_format=archive_format, bundle_mode=bundle_mode
    )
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
) -> tuple[int, str, int, str, str]:
    max_bytes = min(cap.max_size_bytes, settings.max_upload_size_mb * 1024 * 1024)
    path, original_size, original_digest = await asyncio.to_thread(
        _spool_upload_to_temp, source, max_bytes=max_bytes
    )
    from app.modules.files.transform import prepare_stored_blob

    compression = getattr(cap, "compression", None) or COMPRESSION_NONE
    archive_format = getattr(cap, "archive_format", None) or ARCHIVE_NONE
    bundle_mode = getattr(cap, "bundle_mode", None)
    _validate_transform(
        compression=compression, archive_format=archive_format, bundle_mode=bundle_mode
    )
    final_path = path
    final_compression = compression
    archive_fmt = None
    bmode = None
    content_type = cap.staging_content_type
    filename = cap.filename or "file"
    if archive_format == ARCHIVE_ZIP and bundle_mode == ZIP_STORE_ARCHIVE:
        if compression != COMPRESSION_NONE:
            raise AppError(
                "VALIDATION_ERROR",
                message="Use compression for file content or archive_format=zip as container, not both",
            )
        from app.modules.files.transform import build_zip, make_temp_path

        zip_path = make_temp_path("sg-zip-")
        arcname = os.path.basename(filename) or "file"
        await asyncio.to_thread(build_zip, [(arcname, path)], zip_path)
        final_path = zip_path
        final_compression = COMPRESSION_NONE
        archive_fmt = ARCHIVE_ZIP
        bmode = ZIP_STORE_ARCHIVE
        content_type = "application/zip"
    elif archive_format == ARCHIVE_ZIP and bundle_mode == ZIP_STORE_EACH:
        # handled specially by router; not supported in single-shot staged upload
        try:
            os.remove(path)
        except OSError:
            pass
        raise AppError(
            "VALIDATION_ERROR",
            message="bundle_mode=each is not supported for one-time upload URLs; use multipart upload",
        )

    blob = await asyncio.to_thread(
        prepare_stored_blob,
        final_path,
        compression=final_compression,
        original_sha256=original_digest,
        original_size=original_size,
    )
    try:
        adapter = build_storage(provider)
        with open(blob.path, "rb") as f:
            await adapter.upload(
                key=cap.staging_storage_key or f"uploads/{cap.id}/staged",
                source=f,
                content_type=content_type,
                size_bytes=blob.stored_size,
            )
        await mark_provider_health(db, provider, healthy=True)
        # stash transform metadata on cap for finalize
        cap.staging_size_bytes = blob.stored_size
        cap.staging_sha256 = original_digest
        cap.staging_content_type = content_type
        cap.compression = final_compression
        cap.archive_format = archive_fmt or ARCHIVE_NONE
        cap.bundle_mode = bmode
        # store original_* on staging fields? reuse staging_sha256 as original; add no new cols on cap except compression/archive/bundle
        await db.flush()
        return blob.stored_size, original_digest, original_size, original_digest, final_compression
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
        if blob.path != final_path:
            try:
                os.remove(blob.path)
            except OSError:
                pass
        if final_path != path:
            try:
                os.remove(final_path)
            except OSError:
                pass
        try:
            os.remove(path)
        except OSError:
            pass


async def get_scoped_file(db: AsyncSession, *, app: Application, file_id: str) -> FileObject:
    row = await db.get(FileObject, file_id)
    if not row or row.application_id != app.id or row.status != STATUS_ACTIVE:
        raise AppError("FILE_NOT_FOUND")
    return row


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

    orig_digest = original_sha256 or digest
    orig_size = original_size_bytes if original_size_bytes is not None else size_bytes

    if cap.on_duplicate in {DEDUP_REUSE, DEDUP_REJECT}:
        await db.execute(
            text("SELECT pg_advisory_xact_lock(:k)"), {"k": _dedupe_lock_key(app.id, orig_digest)}
        )
    existing = await _find_existing(db, app_id=app.id, digest=orig_digest)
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
        cap.staging_sha256 = orig_digest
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
