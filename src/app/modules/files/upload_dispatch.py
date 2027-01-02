from __future__ import annotations

from fastapi import UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db.models import Application, FileObject, StorageProvider
from app.modules.files.common import resolve_file_url
from app.modules.files.helpers import file_out, force_gateway
from app.modules.files.upload import store_upload
from app.modules.files.upload_bundle import store_files_as_zip_archive
from app.modules.files.upload_entries import store_zip_entries_as_files


async def prepare_upload_item(
    row: FileObject,
    deduped: bool,
    provider: StorageProvider | None,
    *,
    gateway: bool,
) -> dict[str, object]:
    url = await resolve_file_url(
        provider,
        file_id=row.id,
        storage_key=row.storage_key,
        visibility=row.visibility,
        force_gateway=gateway,
    )
    return file_out(row, url=url, deduped=deduped).model_dump()


async def dispatch_zip_each(
    db: AsyncSession,
    *,
    app: Application,
    uploads: list[UploadFile],
    visibility: str,
    on_duplicate: str,
    auto_switch: bool,
    retention_mode: str,
    idle_days: int | None,
    compression: str,
    compress_requested: bool,
) -> list[dict[str, object]]:
    if len(uploads) != 1:
        raise AppError("VALIDATION_ERROR", message="bundle_mode=each expects a single zip upload")
    rows = await store_zip_entries_as_files(
        db,
        app=app,
        upload=uploads[0],
        visibility=visibility,
        on_duplicate=on_duplicate,
        auto_switch=auto_switch,
        retention_mode=retention_mode,
        expires_at=None,
        idle_days=idle_days,
        compression=compression,
        compress_requested=compress_requested,
    )
    items: list[dict[str, object]] = []
    for row, deduped, provider in rows:
        items.append(await prepare_upload_item(row, deduped, provider, gateway=force_gateway(row)))
    return items


async def dispatch_zip_archive(
    db: AsyncSession,
    *,
    app: Application,
    uploads: list[UploadFile],
    visibility: str,
    on_duplicate: str,
    auto_switch: bool,
    retention_mode: str,
    idle_days: int | None,
    archive_name: str,
) -> list[dict[str, object]]:
    row, deduped, provider = await store_files_as_zip_archive(
        db,
        app=app,
        uploads=uploads,
        visibility=visibility,
        on_duplicate=on_duplicate,
        auto_switch=auto_switch,
        retention_mode=retention_mode,
        expires_at=None,
        idle_days=idle_days,
        archive_name=archive_name,
    )
    item = await prepare_upload_item(row, deduped, provider, gateway=True)
    return [item]


async def dispatch_standard(
    db: AsyncSession,
    *,
    app: Application,
    uploads: list[UploadFile],
    visibility: str,
    on_duplicate: str,
    auto_switch: bool,
    retention_mode: str,
    idle_days: int | None,
    compression: str,
    compress_requested: bool,
    archive_format: str,
    bundle_mode: str | None,
) -> list[dict[str, object]]:
    items: list[dict[str, object]] = []
    for upload in uploads:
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
            compress_requested=compress_requested,
            archive_format=archive_format,
            bundle_mode=bundle_mode,
        )
        items.append(await prepare_upload_item(row, deduped, provider, gateway=force_gateway(row)))
    return items
