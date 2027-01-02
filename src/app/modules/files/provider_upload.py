from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.logging import logger
from app.db.models import FileObject, StorageProvider
from app.modules.files.selector import select_provider
from app.modules.files.storage.base import StorageAdapter
from app.modules.files.storage.factory import build_storage
from app.modules.providers.service import mark_provider_health
from app.shared.ids import new_id


async def upload_blob_to_provider(
    db: AsyncSession,
    *,
    blob_path: str,
    blob_size: int,
    content_type: str,
    auto_switch: bool,
    log_failure: bool = False,
) -> tuple[StorageProvider, str, StorageAdapter]:
    excluded: set[str] = set()
    while True:
        try:
            provider = await select_provider(
                db,
                size_bytes=blob_size,
                auto_switch=auto_switch,
                exclude_ids=excluded,
            )
        except AppError as exc:
            if excluded and exc.code in {"PROVIDER_NOT_CONFIGURED", "PROVIDER_UNAVAILABLE"}:
                raise AppError("PROVIDER_UNAVAILABLE") from exc
            raise
        try:
            adapter = build_storage(provider)
        except Exception:
            await mark_provider_health(db, provider, healthy=False)
            excluded.add(provider.id)
            if auto_switch:
                continue
            raise AppError("PROVIDER_UNAVAILABLE") from None
        key = new_id()
        try:
            with open(blob_path, "rb") as source:
                await adapter.upload(
                    key=key,
                    source=source,
                    content_type=content_type,
                    size_bytes=blob_size,
                )
        except Exception:
            if log_failure:
                logger.warning(
                    "provider_upload_failed provider_id=%s provider=%s auto_switch=%s",
                    provider.id,
                    provider.name,
                    auto_switch,
                )
            await mark_provider_health(db, provider, healthy=False)
            excluded.add(provider.id)
            if auto_switch:
                continue
            raise AppError("PROVIDER_UNAVAILABLE") from None
        return provider, key, adapter


async def persist_file_row(
    db: AsyncSession,
    *,
    row: FileObject,
    provider: StorageProvider,
    adapter: StorageAdapter,
) -> FileObject:
    db.add(row)
    try:
        await db.commit()
    except Exception:
        await db.rollback()
        try:
            await adapter.delete(key=row.storage_key)
        except Exception:
            logger.exception(
                "upload_rollback_delete_failed provider_id=%s key=%s",
                provider.id,
                row.storage_key,
            )
        raise
    await db.refresh(row)
    await mark_provider_health(db, provider, healthy=True)
    return row
