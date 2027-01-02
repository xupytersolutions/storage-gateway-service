from __future__ import annotations

import asyncio
import hashlib
import os
import tempfile
from typing import IO

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.constants import (
    ARCHIVE_NONE,
    ARCHIVE_ZIP,
    COMPRESSION_NONE,
    ZIP_STORE_ARCHIVE,
    ZIP_STORE_EACH,
)
from app.core.errors import AppError
from app.core.logging import logger
from app.db.models import StorageProvider, UploadCapability
from app.modules.files.common import validate_transform
from app.modules.files.storage.factory import build_storage
from app.modules.files.transform_compress import StoredBlob
from app.modules.providers.service import mark_provider_health


def spool_upload_to_temp(source: IO[bytes], *, max_bytes: int) -> tuple[str, int, str]:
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


async def _prepare_staged_content(
    cap: UploadCapability, path: str
) -> tuple[str, str, str | None, str | None, str | None]:
    compression = getattr(cap, "compression", None) or COMPRESSION_NONE
    archive_format = getattr(cap, "archive_format", None) or ARCHIVE_NONE
    bundle_mode = getattr(cap, "bundle_mode", None)
    validate_transform(
        compression=compression, archive_format=archive_format, bundle_mode=bundle_mode
    )
    final_path = path
    final_compression = compression
    archive_fmt: str | None = None
    bmode: str | None = None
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
    return final_path, final_compression, archive_fmt, bmode, content_type


async def _upload_staged_blob(
    db: AsyncSession,
    *,
    cap: UploadCapability,
    provider: StorageProvider,
    blob: StoredBlob,
    path: str,
    final_path: str,
    content_type: str | None,
    final_compression: str,
    archive_fmt: str | None,
    bmode: str | None,
    original_size: int,
    original_digest: str,
) -> tuple[int, str, int, str, str]:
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
        return (
            blob.stored_size,
            original_digest,
            original_size,
            original_digest,
            final_compression,
        )
    except AppError:
        raise
    except Exception as e:
        await mark_provider_health(db, provider, healthy=False)
        try:
            await build_storage(provider).delete(key=cap.staging_storage_key or "")
        except Exception:
            logger.warning("staging_upload_delete_failed capability_id=%s", cap.id)
        logger.warning(
            "staged_upload_storage_failed capability_id=%s provider_id=%s",
            cap.id,
            provider.id,
            exc_info=e,
        )
        raise AppError("PROVIDER_UNAVAILABLE") from e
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


async def store_staged_upload(
    db: AsyncSession,
    *,
    cap: UploadCapability,
    provider: StorageProvider,
    source: IO[bytes],
) -> tuple[int, str, int, str, str]:
    max_bytes = min(cap.max_size_bytes, settings.max_upload_size_mb * 1024 * 1024)
    path, original_size, original_digest = await asyncio.to_thread(
        spool_upload_to_temp, source, max_bytes=max_bytes
    )
    from app.modules.files.transform import prepare_stored_blob

    (
        final_path,
        final_compression,
        archive_fmt,
        bmode,
        content_type,
    ) = await _prepare_staged_content(cap, path)

    blob = await asyncio.to_thread(
        prepare_stored_blob,
        final_path,
        compression=final_compression,
        original_sha256=original_digest,
        original_size=original_size,
    )
    return await _upload_staged_blob(
        db,
        cap=cap,
        provider=provider,
        blob=blob,
        path=path,
        final_path=final_path,
        content_type=content_type,
        final_compression=final_compression,
        archive_fmt=archive_fmt,
        bmode=bmode,
        original_size=original_size,
        original_digest=original_digest,
    )
