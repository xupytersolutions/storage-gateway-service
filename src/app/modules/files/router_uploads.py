from __future__ import annotations

import tempfile

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request as StarletteRequest

from app.config import settings
from app.core.constants import FILE_SCOPE_WRITE
from app.core.errors import AppError
from app.core.logging import logger
from app.db.models import ApiKey, Application, StorageProvider
from app.db.session import get_db_session
from app.modules.files.common import resolve_file_url
from app.modules.files.deps import require_file_scope
from app.modules.files.helpers import file_out
from app.modules.files.schemas import UploadUrlCreate, UploadUrlOut
from app.modules.files.service import (
    acquire_upload_lease,
    create_upload_capability,
    fail_upload_capability,
    finalize_upload_capability,
    store_staged_upload,
)
from app.shared.envelope import envelope

router = APIRouter(prefix="/files", tags=["files"])
public_upload_router = APIRouter(tags=["uploads"])


@router.post("/upload-urls", status_code=201)
async def create_upload_url(
    request: Request,
    payload: UploadUrlCreate,
    ctx: tuple[ApiKey, Application] = Depends(require_file_scope(FILE_SCOPE_WRITE)),  # noqa: B008
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    key, app = ctx
    cap, token = await create_upload_capability(
        db,
        app=app,
        created_by_api_key_id=key.id,
        filename=payload.filename,
        content_types=payload.content_types,
        max_size_bytes=payload.max_size_bytes,
        expires_in_seconds=payload.expires_in_seconds,
        visibility=payload.visibility,
        on_duplicate=payload.on_duplicate,
        retention_mode=payload.retention_mode,
        idle_days=payload.idle_days,
        compression=payload.compression,
        archive_format=payload.archive_format,
        bundle_mode=payload.bundle_mode,
    )
    upload_url = f"{settings.api_prefix}/uploads/{token}"
    out = UploadUrlOut(
        id=cap.id,
        application_id=cap.application_id,
        upload_url=upload_url,
        token_expires_at=cap.expires_at,
        max_size_bytes=cap.max_size_bytes,
        content_types=list(cap.allowed_content_types or []),
        filename=cap.filename or "",
        visibility=cap.visibility,  # type: ignore[arg-type]
        status=cap.status,
        compression=getattr(cap, "compression", "none") or "none",  # type: ignore[arg-type]
        archive_format=getattr(cap, "archive_format", "none") or "none",  # type: ignore[arg-type]
        bundle_mode=getattr(cap, "bundle_mode", None),  # type: ignore[arg-type]
    )
    return envelope(request, out.model_dump(), status_code=201)


async def _release_lease(
    db: AsyncSession, *, capability_id: str, lease_owner: str, reason: str
) -> None:
    if not lease_owner:
        return
    try:
        await fail_upload_capability(
            db, capability_id=capability_id, lease_owner=lease_owner, reason=reason
        )
    except Exception:
        logger.warning("upload_capability_fail_release_error capability_id=%s", capability_id)


@public_upload_router.put("/uploads/{token}")
async def upload_by_capability(
    token: str,
    request: StarletteRequest,
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    content_type = request.headers.get("content-type")
    raw_length = request.headers.get("content-length")
    content_length = int(raw_length) if raw_length and raw_length.isdigit() else None
    cap, provider = await acquire_upload_lease(
        db, token=token, content_type=content_type, content_length=content_length
    )
    lease_owner = cap.lease_owner or ""
    try:
        max_bytes = min(cap.max_size_bytes, settings.max_upload_size_mb * 1024 * 1024)
        with tempfile.SpooledTemporaryFile(max_size=1024 * 1024) as spool:
            received = 0
            async for chunk in request.stream():
                received += len(chunk)
                if received > max_bytes:
                    raise AppError("FILE_TOO_LARGE", message="File exceeds max allowed size")
                spool.write(chunk)
            spool.seek(0)
            size_bytes, digest, original_size, original_digest, _ = await store_staged_upload(
                db, cap=cap, provider=provider, source=spool
            )
        row, deduped = await finalize_upload_capability(
            db,
            capability_id=cap.id,
            lease_owner=lease_owner,
            size_bytes=size_bytes,
            digest=digest,
            original_size_bytes=original_size,
            original_sha256=original_digest,
        )
        provider_row = (
            await db.get(StorageProvider, row.provider_id) if row.provider_id else provider
        )
        url = await resolve_file_url(
            provider_row, file_id=row.id, storage_key=row.storage_key, visibility=row.visibility
        )
        return envelope(
            request, file_out(row, url=url, deduped=deduped).model_dump(), status_code=201
        )
    except AppError as exc:
        terminal = {
            "UPLOAD_URL_CONSUMED",
            "UPLOAD_URL_EXPIRED",
            "UPLOAD_URL_NOT_FOUND",
            "FILE_DUPLICATE",
        }
        if exc.code not in terminal:
            await _release_lease(db, capability_id=cap.id, lease_owner=lease_owner, reason=exc.code)
        raise
    except Exception as exc:
        await _release_lease(
            db, capability_id=cap.id, lease_owner=lease_owner, reason="internal_error"
        )
        logger.exception("upload_capability_failed capability_id=%s", cap.id)
        raise AppError("PROVIDER_UNAVAILABLE") from exc
