from typing import Literal

from fastapi import APIRouter, Depends, File, Form, Header, Query, Request, UploadFile
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request as StarletteRequest

from app.core.config import settings
from app.core.constants import (
    DEDUP_REUSE,
    FILE_SCOPE_DELETE,
    FILE_SCOPE_READ,
    FILE_SCOPE_WRITE,
    RETENTION_EXPIRES_AT,
    RETENTION_KEEP,
    STATUS_ACTIVE,
    STATUS_DELETED,
    VISIBILITY_PRIVATE,
    VISIBILITY_PUBLIC,
)
from app.core.errors import AppError
from app.core.logging import logger
from app.db.models import ApiKey, Application, FileObject, StorageProvider
from app.db.session import get_db_session
from app.modules.files.deps import require_file_scope
from app.modules.files.schemas import FileOut, Retention, UploadUrlCreate, UploadUrlOut
from app.modules.files.service import (
    acquire_upload_lease,
    create_upload_capability,
    fail_upload_capability,
    finalize_upload_capability,
    resolve_file_url,
    store_staged_upload,
    store_upload,
)
from app.modules.files.storage.factory import build_storage
from app.shared.envelope import envelope
from app.shared.time import utc_now

router = APIRouter(prefix="/files", tags=["files"])
public_upload_router = APIRouter(tags=["uploads"])


def _retention(row: FileObject) -> Retention:
    mode = (
        row.retention_mode
        if row.retention_mode in {RETENTION_KEEP, RETENTION_EXPIRES_AT, "idle"}
        else RETENTION_KEEP
    )
    return Retention(mode=mode, expires_at=row.expires_at, idle_days=row.idle_days)  # type: ignore[arg-type]


def _out(row: FileObject, *, url: str | None, deduped: bool = False) -> FileOut:
    return FileOut(
        id=row.id,
        application_id=row.application_id,
        filename=row.filename,
        content_type=row.content_type,
        size_bytes=row.size_bytes,
        sha256=row.sha256,
        provider=row.provider_name,
        visibility=row.visibility,  # type: ignore[arg-type]
        status=row.status,
        deduped=deduped,
        retention=_retention(row),
        last_accessed_at=row.last_accessed_at,
        created_at=row.created_at,
        url=url,
        download_url=f"{settings.api_prefix}/files/{row.id}/download",
    )


@router.post("", status_code=201)
async def upload_files(
    request: Request,
    file: list[UploadFile] = File(...),  # noqa: B008
    visibility: Literal["private", "public"] = Form(default=VISIBILITY_PRIVATE),
    on_duplicate: Literal["allow", "reuse", "reject"] = Form(default=DEDUP_REUSE),
    auto_switch: bool = Form(default=settings.default_auto_switch),
    retention_mode: Literal["keep", "expires_at", "idle"] = Form(default=RETENTION_KEEP),
    idle_days: int | None = Form(default=None),
    ctx: tuple[ApiKey, Application] = Depends(require_file_scope(FILE_SCOPE_WRITE)),  # noqa: B008
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    _, app = ctx
    items: list[dict[str, object]] = []
    for upload in file:
        row, deduped, provider = await store_upload(
            db,
            app=app,
            upload=upload,
            visibility=visibility,
            on_duplicate=on_duplicate,
            auto_switch=auto_switch,
            retention_mode=retention_mode,
            expires_at=None,
            idle_days=idle_days,
        )
        url = await resolve_file_url(
            provider, file_id=row.id, storage_key=row.storage_key, visibility=row.visibility
        )
        items.append(_out(row, url=url, deduped=deduped).model_dump())
    return envelope(request, items, status_code=201, total=len(items))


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
    )
    return envelope(request, out.model_dump(), status_code=201)


@public_upload_router.put("/uploads/{token}")
async def upload_by_capability(
    token: str,
    request: StarletteRequest,
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    content_type = request.headers.get("content-type")
    content_length_raw = request.headers.get("content-length")
    content_length = (
        int(content_length_raw) if content_length_raw and content_length_raw.isdigit() else None
    )
    cap, provider = await acquire_upload_lease(
        db, token=token, content_type=content_type, content_length=content_length
    )
    lease_owner = cap.lease_owner or ""
    try:
        import tempfile

        max_bytes = min(cap.max_size_bytes, settings.max_upload_size_mb * 1024 * 1024)
        spool = tempfile.SpooledTemporaryFile(max_size=1024 * 1024)
        received = 0
        async for chunk in request.stream():
            received += len(chunk)
            if received > max_bytes:
                raise AppError("FILE_TOO_LARGE", message="File exceeds max allowed size")
            spool.write(chunk)
        spool.seek(0)
        try:
            size_bytes, digest = await store_staged_upload(
                db, cap=cap, provider=provider, source=spool
            )
            row, deduped = await finalize_upload_capability(
                db,
                capability_id=cap.id,
                lease_owner=lease_owner,
                size_bytes=size_bytes,
                digest=digest,
            )
        finally:
            spool.close()
        # resolve URL
        provider_row = (
            await db.get(StorageProvider, row.provider_id) if row.provider_id else provider
        )
        url = await resolve_file_url(
            provider_row, file_id=row.id, storage_key=row.storage_key, visibility=row.visibility
        )
        out = _out(row, url=url, deduped=deduped)
        return envelope(request, out.model_dump(), status_code=201)
    except AppError as e:
        # release lease for retry on transient/storage/validation-during-upload cases except terminal ones
        terminal = {
            "UPLOAD_URL_CONSUMED",
            "UPLOAD_URL_EXPIRED",
            "UPLOAD_URL_NOT_FOUND",
            "FILE_DUPLICATE",
        }
        if e.code not in terminal and lease_owner:
            try:
                await fail_upload_capability(
                    db, capability_id=cap.id, lease_owner=lease_owner, reason=e.code
                )
            except Exception:
                logger.warning("upload_capability_fail_release_error capability_id=%s", cap.id)
        raise
    except Exception as e:
        if lease_owner:
            try:
                await fail_upload_capability(
                    db, capability_id=cap.id, lease_owner=lease_owner, reason="internal_error"
                )
            except Exception:
                logger.warning("upload_capability_fail_release_error capability_id=%s", cap.id)
        raise AppError("PROVIDER_UNAVAILABLE", message=f"Upload failed: {e}") from e


@router.get("")
async def list_files(
    request: Request,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
    ctx: tuple[ApiKey, Application] = Depends(require_file_scope(FILE_SCOPE_READ)),  # noqa: B008
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    _, app = ctx
    total_res = await db.execute(
        select(func.count())
        .select_from(FileObject)
        .where(FileObject.application_id == app.id, FileObject.status == STATUS_ACTIVE)
    )
    total = int(total_res.scalar_one() or 0)
    res = await db.execute(
        select(FileObject)
        .where(FileObject.application_id == app.id, FileObject.status == STATUS_ACTIVE)
        .order_by(FileObject.created_at.desc())
        .offset(skip)
        .limit(limit)
    )
    rows = list(res.scalars().all())
    items: list[dict[str, object]] = []
    for row in rows:
        provider = await db.get(StorageProvider, row.provider_id) if row.provider_id else None
        items.append(
            _out(
                row,
                url=await resolve_file_url(
                    provider,
                    file_id=row.id,
                    storage_key=row.storage_key,
                    visibility=row.visibility,
                ),
            ).model_dump()
        )
    return envelope(request, items, total=total, skip=skip, limit=limit)


@router.get("/{file_id}")
async def get_file(
    file_id: str,
    request: Request,
    ctx: tuple[ApiKey, Application] = Depends(require_file_scope(FILE_SCOPE_READ)),  # noqa: B008
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    _, app = ctx
    row = await db.get(FileObject, file_id)
    if not row or row.application_id != app.id or row.status != STATUS_ACTIVE:
        raise AppError("FILE_NOT_FOUND")
    provider = await db.get(StorageProvider, row.provider_id) if row.provider_id else None
    resp = envelope(
        request,
        _out(
            row,
            url=await resolve_file_url(
                provider, file_id=row.id, storage_key=row.storage_key, visibility=row.visibility
            ),
        ).model_dump(),
    )
    resp.headers["Cache-Control"] = "no-store"
    return resp


@router.delete("/{file_id}", status_code=204)
async def delete_file(
    file_id: str,
    request: Request,
    ctx: tuple[ApiKey, Application] = Depends(require_file_scope(FILE_SCOPE_DELETE)),  # noqa: B008
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    _, app = ctx
    row = await db.get(FileObject, file_id)
    if not row or row.application_id != app.id or row.status != STATUS_ACTIVE:
        raise AppError("FILE_NOT_FOUND")
    provider = await db.get(StorageProvider, row.provider_id) if row.provider_id else None
    if provider:
        adapter = build_storage(provider)
        try:
            await adapter.delete(key=row.storage_key)
        except Exception as e:
            raise AppError("PROVIDER_UNAVAILABLE", message=f"Storage delete failed: {e}") from e
    row.status = STATUS_DELETED
    row.deleted_at = utc_now()
    await db.commit()
    return Response(status_code=204)


@router.get("/{file_id}/download")
async def download_file(
    file_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
    authorization: str | None = Header(default=None),  # noqa: B008
):
    row = await db.get(FileObject, file_id)
    if not row or row.status != STATUS_ACTIVE:
        raise AppError("FILE_NOT_FOUND")
    # public files can be downloaded without auth; private require read scope
    if row.visibility != VISIBILITY_PUBLIC:
        if not authorization or not authorization.lower().startswith("bearer "):
            raise AppError("UNAUTHORIZED")
        token = authorization.split(" ", 1)[1].strip()
        from app.modules.applications.service import authenticate_api_key, require_scope

        key, app = await authenticate_api_key(db, token)
        require_scope(key, FILE_SCOPE_READ)
        if row.application_id != app.id:
            raise AppError("FILE_NOT_FOUND")
    provider = await db.get(StorageProvider, row.provider_id) if row.provider_id else None
    if not provider:
        raise AppError("PROVIDER_NOT_FOUND")
    adapter = build_storage(provider)

    # range support (single range)
    start = 0
    end = row.size_bytes - 1
    status_code = 200
    range_header = request.headers.get("range")
    if range_header and range_header.startswith("bytes="):
        try:
            spec = range_header[6:]
            a, b = spec.split("-", 1)
            if a == "":
                suffix = int(b)
                start = max(row.size_bytes - suffix, 0)
            else:
                start = int(a)
                if b:
                    end = int(b)
            end = min(end, row.size_bytes - 1)
            if start >= row.size_bytes:
                return Response(
                    status_code=416, headers={"Content-Range": f"bytes */{row.size_bytes}"}
                )
            status_code = 206
        except Exception:
            start, end, status_code = 0, row.size_bytes - 1, 200

    headers = {
        "Accept-Ranges": "bytes",
        "Content-Disposition": f'attachment; filename="{row.filename.replace('"', "")}"',
        "ETag": f'"{row.sha256}"',
        "X-Content-Type-Options": "nosniff",
    }
    if status_code == 206:
        headers["Content-Range"] = f"bytes {start}-{end}/{row.size_bytes}"
        headers["Content-Length"] = str(end - start + 1)
    else:
        headers["Content-Length"] = str(row.size_bytes)
    if row.visibility == VISIBILITY_PUBLIC:
        headers["Cache-Control"] = "public, max-age=31536000, immutable"
    else:
        headers["Cache-Control"] = "private, max-age=3600"
        headers["Vary"] = "Authorization"

    # conditional GET
    inm = request.headers.get("if-none-match")
    if inm and inm.strip() == headers["ETag"]:
        notmod = Response(
            status_code=304, headers={k: v for k, v in headers.items() if k != "Content-Length"}
        )
        return notmod

    body = adapter.download(key=row.storage_key, start=start, end=end)
    now = utc_now()
    should_touch = (
        row.last_accessed_at is None
        or (now - row.last_accessed_at).total_seconds() >= settings.last_access_touch_seconds
    )
    if should_touch:
        row.last_accessed_at = now
        await db.commit()
    return StreamingResponse(
        body,
        status_code=status_code,
        media_type=row.content_type or "application/octet-stream",
        headers=headers,
    )
