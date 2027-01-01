from __future__ import annotations

from typing import Literal, cast

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import Response, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import (
    COMPRESSION_NONE,
    DOWNLOAD_FORMAT_STORED,
    DOWNLOAD_FORMAT_ZIP,
    FILE_SCOPE_READ,
    VISIBILITY_PUBLIC,
)
from app.core.errors import AppError
from app.core.logging import (
    api_key_id_ctx,
    application_id_ctx,
    tenant_id_ctx,
    user_id_ctx,
)
from app.db.models import ApiKey, Application, FileObject, StorageProvider
from app.db.session import get_db_session
from app.modules.files.deps import require_file_scope
from app.modules.files.download_zip import prepare_bundle_zip, prepare_compressed_zip
from app.modules.files.helpers import (
    cache_control,
    download_disposition,
    iter_temp_file,
    parse_byte_range,
    safe_zip_name,
)
from app.modules.files.storage.base import StorageAdapter
from app.modules.files.storage.factory import build_storage
from app.modules.files.transform import iter_decompressed

router = APIRouter(prefix="/files", tags=["files"])


async def _authenticated_request_access(
    db: AsyncSession, *, request: Request, row: FileObject, authorization: str | None
) -> None:
    if row.visibility == VISIBILITY_PUBLIC:
        return
    if not authorization or not authorization.lower().startswith("bearer "):
        raise AppError("UNAUTHORIZED")
    token = authorization.split(" ", 1)[1].strip()
    from app.modules.applications.service import authenticate_api_key, require_scope

    key, app = await authenticate_api_key(db, token)
    require_scope(key, FILE_SCOPE_READ)
    if row.application_id != app.id:
        raise AppError("FILE_NOT_FOUND")
    request.state.application_id = app.id
    request.state.api_key_id = key.id
    request.state.tenant_id = app.id
    request.state.user_id = key.id
    application_id_ctx.set(app.id)
    tenant_id_ctx.set(app.id)
    api_key_id_ctx.set(key.id)
    user_id_ctx.set(key.id)


@router.get("/{file_id}/download")
async def download_file(
    file_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
    authorization: str | None = Header(default=None),  # noqa: B008
    format: Literal["original", "stored", "zip"] = Query(default="original"),
):
    row = await db.get(FileObject, file_id)
    if not row or row.status != "active":
        raise AppError("FILE_NOT_FOUND")
    await _authenticated_request_access(db, request=request, row=row, authorization=authorization)
    provider = await db.get(StorageProvider, row.provider_id) if row.provider_id else None
    if not provider:
        raise AppError("PROVIDER_NOT_FOUND")
    adapter = build_storage(provider)
    compression = getattr(row, "compression", "none") or "none"
    original_size = getattr(row, "original_size_bytes", None) or row.size_bytes
    filename = row.filename or row.id
    etag = f'"{row.sha256}"'

    async def body_all():
        async for chunk in adapter.download(key=row.storage_key, start=0, end=None):
            yield chunk

    if request.headers.get("if-none-match") == etag and format != DOWNLOAD_FORMAT_ZIP:
        return Response(status_code=304, headers={"ETag": etag})

    if format == DOWNLOAD_FORMAT_STORED:
        return _stream_stored_or_range(
            adapter=adapter,
            row=row,
            request=request,
            filename=filename,
            etag=etag,
            compression=compression,
        )

    if format == DOWNLOAD_FORMAT_ZIP:
        return await _stream_zip(
            adapter=adapter,
            row=row,
            filename=filename,
            compression=compression,
            etag=etag,
        )

    if compression == COMPRESSION_NONE:
        return _stream_stored_or_range(
            adapter=adapter,
            row=row,
            request=request,
            filename=filename,
            etag=etag,
        )

    headers = {
        "Content-Disposition": download_disposition(filename),
        "ETag": etag,
        "X-Content-Compression": "identity",
    }
    if original_size:
        headers["Content-Length"] = str(original_size)
    resp = StreamingResponse(
        iter_decompressed(body_all(), compression=compression),
        media_type=row.content_type or "application/octet-stream",
        headers=headers,
    )
    resp.headers["Cache-Control"] = cache_control(row)
    return resp


def _stream_stored_or_range(
    *,
    adapter: StorageAdapter,
    row: FileObject,
    request: Request,
    filename: str,
    etag: str,
    compression: str | None = None,
) -> StreamingResponse:
    start, end, status_code = parse_byte_range(request.headers.get("range"), row.size_bytes)
    headers = {
        "Content-Disposition": download_disposition(filename),
        "Accept-Ranges": "bytes",
        "ETag": etag,
    }
    if compression is not None:
        headers["X-Content-Compression"] = compression
    if status_code == 206:
        headers["Content-Range"] = f"bytes {start}-{end}/{row.size_bytes}"
        headers["Content-Length"] = str(end - start + 1)
    download = adapter.download
    body = download(key=row.storage_key, start=start, end=end)
    resp = StreamingResponse(
        body,
        status_code=status_code,
        media_type=row.content_type or "application/octet-stream",
        headers=headers,
    )
    resp.headers["Cache-Control"] = cache_control(row)
    return resp


async def _stream_zip(
    *,
    adapter: StorageAdapter,
    row: FileObject,
    filename: str,
    compression: str,
    etag: str,
) -> StreamingResponse:
    is_archive = bool(getattr(row, "is_archive", False))
    archive_format = getattr(row, "archive_format", None)
    if is_archive and archive_format == "zip" and compression == COMPRESSION_NONE:
        headers = {
            "Content-Disposition": download_disposition(safe_zip_name(filename)),
            "ETag": etag,
        }
        download = adapter.download
        body = download(key=row.storage_key, start=0, end=None)
        resp = StreamingResponse(body, media_type="application/zip", headers=headers)
        resp.headers["Cache-Control"] = cache_control(row)
        return resp
    tmp_path = await prepare_compressed_zip(adapter, row, compression)
    headers = {"Content-Disposition": download_disposition(safe_zip_name(filename))}
    resp = StreamingResponse(
        iter_temp_file(tmp_path), media_type="application/zip", headers=headers
    )
    resp.headers["Cache-Control"] = cache_control(row)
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
    if not all(isinstance(item, str) for item in raw_list_obj):
        raise AppError("VALIDATION_ERROR", message="file_ids must be a non-empty string array")
    file_ids = [str(item) for item in raw_list_obj]
    if len(file_ids) > 100:
        raise AppError("VALIDATION_ERROR", message="Too many file_ids")
    raw_name = payload.get("filename")
    archive_name = str(raw_name) if isinstance(raw_name, str) and raw_name else "bundle.zip"
    tmp_path = await prepare_bundle_zip(db, app=app, file_ids=file_ids, archive_name=archive_name)
    headers = {"Content-Disposition": download_disposition(safe_zip_name(archive_name))}
    return StreamingResponse(
        iter_temp_file(tmp_path), media_type="application/zip", headers=headers
    )
