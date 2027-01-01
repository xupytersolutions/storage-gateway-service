import os
from typing import Literal, cast

from fastapi import APIRouter, Depends, File, Form, Header, Query, Request, UploadFile
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request as StarletteRequest

from app.core.config import settings
from app.core.constants import (
    ARCHIVE_NONE,
    COMPRESSION_NONE,
    DEDUP_REUSE,
    DOWNLOAD_FORMAT_STORED,
    DOWNLOAD_FORMAT_ZIP,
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
    get_scoped_file,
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
        compression=getattr(row, "compression", "none") or "none",  # type: ignore[arg-type]
        original_size_bytes=getattr(row, "original_size_bytes", None),
        original_sha256=getattr(row, "original_sha256", None),
        is_archive=bool(getattr(row, "is_archive", False)),
        archive_format=(getattr(row, "archive_format", None) or "none"),  # type: ignore[arg-type]
        bundle_mode=getattr(row, "bundle_mode", None),  # type: ignore[arg-type]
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
    compression: Literal["none", "gzip", "zstd"] = Form(default=COMPRESSION_NONE),
    compress: bool = Form(default=False),
    archive_format: Literal["none", "zip"] = Form(default=ARCHIVE_NONE),
    bundle_mode: Literal["archive", "each"] | None = Form(default=None),
    ctx: tuple[ApiKey, Application] = Depends(require_file_scope(FILE_SCOPE_WRITE)),  # noqa: B008
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    _, app = ctx
    items: list[dict[str, object]] = []
    # bundle_mode=each: interpret a single zip upload as multiple stored files
    if archive_format == "zip" and bundle_mode == "each":
        if len(file) != 1:
            raise AppError(
                "VALIDATION_ERROR", message="bundle_mode=each expects a single zip upload"
            )
        from app.modules.files.service import store_zip_entries_as_files

        rows = await store_zip_entries_as_files(
            db,
            app=app,
            upload=file[0],
            visibility=visibility,
            on_duplicate=on_duplicate,
            auto_switch=auto_switch,
            retention_mode=retention_mode,
            expires_at=None,
            idle_days=idle_days,
            compression=compression,
            compress_requested=compress,
        )
        for row, deduped, provider in rows:
            url = await resolve_file_url(
                provider,
                file_id=row.id,
                storage_key=row.storage_key,
                visibility=row.visibility,
                force_gateway=bool(
                    getattr(row, "compression", "none") != "none"
                    or getattr(row, "is_archive", False)
                ),
            )
            items.append(_out(row, url=url, deduped=deduped).model_dump())
        return envelope(request, items, status_code=201, total=len(items))

    # multi-file as one zip archive
    if archive_format == "zip" and bundle_mode == "archive" and len(file) > 1:
        from app.modules.files.service import store_files_as_zip_archive

        row, deduped, provider = await store_files_as_zip_archive(
            db,
            app=app,
            uploads=file,
            visibility=visibility,
            on_duplicate=on_duplicate,
            auto_switch=auto_switch,
            retention_mode=retention_mode,
            expires_at=None,
            idle_days=idle_days,
            archive_name=request.headers.get("x-archive-name") or "bundle.zip",
        )
        url = await resolve_file_url(
            provider,
            file_id=row.id,
            storage_key=row.storage_key,
            visibility=row.visibility,
            force_gateway=True,
        )
        items.append(_out(row, url=url, deduped=deduped).model_dump())
        return envelope(request, items, status_code=201, total=len(items))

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
            compression=compression,
            compress_requested=compress,
            archive_format=archive_format,
            bundle_mode=bundle_mode,
        )
        url = await resolve_file_url(
            provider,
            file_id=row.id,
            storage_key=row.storage_key,
            visibility=row.visibility,
            force_gateway=bool(
                getattr(row, "compression", "none") != "none" or getattr(row, "is_archive", False)
            ),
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
            (
                size_bytes,
                digest,
                original_size,
                original_digest,
                _compression,
            ) = await store_staged_upload(db, cap=cap, provider=provider, source=spool)
            row, deduped = await finalize_upload_capability(
                db,
                capability_id=cap.id,
                lease_owner=lease_owner,
                size_bytes=size_bytes,
                digest=digest,
                original_size_bytes=original_size,
                original_sha256=original_digest,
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
                    force_gateway=bool(
                        (getattr(row, "compression", "none") or "none") != "none"
                        or getattr(row, "is_archive", False)
                    ),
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
                provider,
                file_id=row.id,
                storage_key=row.storage_key,
                visibility=row.visibility,
                force_gateway=bool(
                    (getattr(row, "compression", "none") or "none") != "none"
                    or getattr(row, "is_archive", False)
                ),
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
    format: Literal["original", "stored", "zip"] = Query(default="original"),
):
    row = await db.get(FileObject, file_id)
    if not row or row.status != STATUS_ACTIVE:
        raise AppError("FILE_NOT_FOUND")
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

    compression = getattr(row, "compression", "none") or "none"
    original_size = getattr(row, "original_size_bytes", None) or row.size_bytes
    filename = row.filename or row.id

    async def _body_all():
        async for chunk in adapter.download(key=row.storage_key, start=0, end=None):
            yield chunk

    etag = f'"{row.sha256}"'
    if request.headers.get("if-none-match") == etag and format != DOWNLOAD_FORMAT_ZIP:
        return Response(status_code=304, headers={"ETag": etag})

    if format == DOWNLOAD_FORMAT_STORED:
        start = 0
        end = row.size_bytes - 1
        status_code = 200
        range_header = request.headers.get("range")
        if range_header and range_header.startswith("bytes="):
            try:
                spec = range_header.removeprefix("bytes=")
                a, b = spec.split("-", 1)
                if a == "":
                    suffix = int(b)
                    start = max(row.size_bytes - suffix, 0)
                else:
                    start = int(a)
                    end = int(b) if b else row.size_bytes - 1
                end = min(end, row.size_bytes - 1)
                if start >= row.size_bytes or start > end:
                    raise ValueError
                status_code = 206
            except Exception:
                start, end, status_code = 0, row.size_bytes - 1, 200
        headers = {
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Accept-Ranges": "bytes",
            "ETag": etag,
            "X-Content-Compression": compression,
        }
        if status_code == 206:
            headers["Content-Range"] = f"bytes {start}-{end}/{row.size_bytes}"
            headers["Content-Length"] = str(end - start + 1)
        body = adapter.download(key=row.storage_key, start=start, end=end)
        resp = StreamingResponse(
            body,
            status_code=status_code,
            media_type=row.content_type or "application/octet-stream",
            headers=headers,
        )
        resp.headers["Cache-Control"] = (
            "public, max-age=3600" if row.visibility == VISIBILITY_PUBLIC else "private, no-store"
        )
        return resp

    if format == DOWNLOAD_FORMAT_ZIP:
        is_archive = bool(getattr(row, "is_archive", False))
        archive_format = getattr(row, "archive_format", None)
        if is_archive and archive_format == "zip" and compression == COMPRESSION_NONE:
            zip_name = filename if filename.lower().endswith(".zip") else f"{filename}.zip"
            headers = {"Content-Disposition": f'attachment; filename="{zip_name}"', "ETag": etag}
            body = adapter.download(key=row.storage_key, start=0, end=None)
            resp = StreamingResponse(body, media_type="application/zip", headers=headers)
            resp.headers["Cache-Control"] = (
                "public, max-age=3600"
                if row.visibility == VISIBILITY_PUBLIC
                else "private, no-store"
            )
            return resp

        import os as _os
        import tempfile
        import zipfile

        from app.modules.files.transform import iter_decompressed

        tmp = tempfile.NamedTemporaryFile(delete=False, prefix="sg-dlzip-", suffix=".zip")
        tmp_path = tmp.name
        tmp.close()
        raw_tmp = tempfile.NamedTemporaryFile(delete=False, prefix="sg-dlraw-")
        raw_path = raw_tmp.name
        raw_tmp.close()
        try:
            with open(raw_path, "wb") as rf:
                async for chunk in iter_decompressed(_body_all(), compression=compression):
                    rf.write(chunk)
            with zipfile.ZipFile(
                tmp_path, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True
            ) as zf:
                arc = getattr(row, "original_filename", None) or filename
                zf.write(raw_path, arcname=_os.path.basename(arc))
        except Exception:
            try:
                _os.remove(raw_path)
            except OSError:
                pass
            try:
                _os.remove(tmp_path)
            except OSError:
                pass
            raise
        try:
            _os.remove(raw_path)
        except OSError:
            pass

        def _iter_zip():
            try:
                with open(tmp_path, "rb") as f:
                    while True:
                        b = f.read(64 * 1024)
                        if not b:
                            break
                        yield b
            finally:
                try:
                    _os.remove(tmp_path)
                except OSError:
                    pass

        zip_name = filename if filename.lower().endswith(".zip") else f"{filename}.zip"
        headers = {"Content-Disposition": f'attachment; filename="{zip_name}"'}
        resp = StreamingResponse(_iter_zip(), media_type="application/zip", headers=headers)
        resp.headers["Cache-Control"] = (
            "public, max-age=3600" if row.visibility == VISIBILITY_PUBLIC else "private, no-store"
        )
        return resp

    # original (default): decompressed bytes
    if compression == COMPRESSION_NONE:
        start = 0
        end = row.size_bytes - 1
        status_code = 200
        range_header = request.headers.get("range")
        if range_header and range_header.startswith("bytes="):
            try:
                spec = range_header.removeprefix("bytes=")
                a, b = spec.split("-", 1)
                if a == "":
                    suffix = int(b)
                    start = max(row.size_bytes - suffix, 0)
                else:
                    start = int(a)
                    end = int(b) if b else row.size_bytes - 1
                end = min(end, row.size_bytes - 1)
                if start >= row.size_bytes or start > end:
                    raise ValueError
                status_code = 206
            except Exception:
                start, end, status_code = 0, row.size_bytes - 1, 200
        headers = {
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Accept-Ranges": "bytes",
            "ETag": etag,
        }
        if status_code == 206:
            headers["Content-Range"] = f"bytes {start}-{end}/{row.size_bytes}"
            headers["Content-Length"] = str(end - start + 1)
        body = adapter.download(key=row.storage_key, start=start, end=end)
        resp = StreamingResponse(
            body,
            status_code=status_code,
            media_type=row.content_type or "application/octet-stream",
            headers=headers,
        )
        resp.headers["Cache-Control"] = (
            "public, max-age=3600" if row.visibility == VISIBILITY_PUBLIC else "private, no-store"
        )
        return resp

    from app.modules.files.transform import iter_decompressed

    headers = {
        "Content-Disposition": f'attachment; filename="{filename}"',
        "ETag": etag,
        "X-Content-Compression": "identity",
    }
    if original_size:
        headers["Content-Length"] = str(original_size)
    body = iter_decompressed(_body_all(), compression=compression)
    resp = StreamingResponse(
        body, media_type=row.content_type or "application/octet-stream", headers=headers
    )
    resp.headers["Cache-Control"] = (
        "public, max-age=3600" if row.visibility == VISIBILITY_PUBLIC else "private, no-store"
    )
    return resp


@router.post("/download-bundle")
async def download_bundle(
    request: Request,
    payload: dict[str, object],
    ctx: tuple[ApiKey, Application] = Depends(require_file_scope(FILE_SCOPE_READ)),  # noqa: B008
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    _, app = ctx
    raw_ids = payload.get("file_ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        raise AppError("VALIDATION_ERROR", message="file_ids must be a non-empty string array")
    raw_list_obj = cast(list[object], raw_ids)
    if not all(isinstance(x, str) for x in raw_list_obj):
        raise AppError("VALIDATION_ERROR", message="file_ids must be a non-empty string array")
    file_ids = [str(x) for x in raw_list_obj]
    if len(file_ids) > 100:
        raise AppError("VALIDATION_ERROR", message="Too many file_ids")
    raw_name = payload.get("filename")
    archive_name = str(raw_name) if isinstance(raw_name, str) and raw_name else "bundle.zip"
    import os as _os
    import tempfile
    import zipfile

    from app.modules.files.transform import iter_decompressed

    tmp = tempfile.NamedTemporaryFile(delete=False, prefix="sg-bundle-", suffix=".zip")
    tmp_path = tmp.name
    tmp.close()
    try:
        with zipfile.ZipFile(
            tmp_path, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True
        ) as zf:
            used: set[str] = set()
            for fid in file_ids:
                row = await get_scoped_file(db, app=app, file_id=str(fid))
                provider = (
                    await db.get(StorageProvider, row.provider_id) if row.provider_id else None
                )
                if not provider:
                    raise AppError("PROVIDER_NOT_FOUND")
                adapter = build_storage(provider)
                compression = getattr(row, "compression", "none") or "none"
                arc = _os.path.basename(
                    getattr(row, "original_filename", None) or row.filename or row.id
                )
                base = arc
                n = 1
                while arc in used:
                    stem, ext = os.path.splitext(base)
                    arc = f"{stem}-{n}{ext}"
                    n += 1
                used.add(arc)
                # write entry streaming into temp file then add (safe)
                raw_tmp = tempfile.NamedTemporaryFile(delete=False, prefix="sg-bentry-")
                raw_path = raw_tmp.name
                raw_tmp.close()
                try:
                    from typing import Any

                    async def _body_all(a: Any = adapter, r: Any = row):
                        async for chunk in a.download(key=r.storage_key, start=0, end=None):
                            yield chunk

                    with open(raw_path, "wb") as rf:
                        async for chunk in iter_decompressed(_body_all(), compression=compression):
                            rf.write(chunk)
                    zf.write(raw_path, arcname=arc)
                finally:
                    try:
                        _os.remove(raw_path)
                    except OSError:
                        pass
    except Exception:
        try:
            _os.remove(tmp_path)
        except OSError:
            pass
        raise

    def _iter_zip():
        try:
            with open(tmp_path, "rb") as f:
                while True:
                    b = f.read(64 * 1024)
                    if not b:
                        break
                    yield b
        finally:
            try:
                _os.remove(tmp_path)
            except OSError:
                pass

    name = archive_name if str(archive_name).lower().endswith(".zip") else f"{archive_name}.zip"
    headers = {"Content-Disposition": f'attachment; filename="{name}"'}
    return StreamingResponse(_iter_zip(), media_type="application/zip", headers=headers)
