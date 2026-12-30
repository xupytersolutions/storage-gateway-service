import asyncio

from sqlalchemy import select

from app.core.config import settings
from app.core.constants import RETENTION_IDLE, STATUS_ACTIVE, STATUS_EXPIRED
from app.core.logging import configure_logging, logger
from app.db.models import FileObject, StorageProvider
from app.db.session import SessionLocal
from app.modules.files.service import cleanup_upload_capabilities
from app.modules.files.storage.factory import build_storage
from app.shared.time import utc_now


async def cleanup_once() -> int:
    now = utc_now()
    async with SessionLocal() as db:
        res = await db.execute(
            select(FileObject)
            .where(FileObject.status == STATUS_ACTIVE)
            .where((FileObject.expires_at.is_not(None)) & (FileObject.expires_at <= now))
            .limit(settings.cleanup_batch_size)
        )
        rows = list(res.scalars().all())
        # idle expiry
        res2 = await db.execute(
            select(FileObject)
            .where(FileObject.status == STATUS_ACTIVE, FileObject.retention_mode == RETENTION_IDLE)
            .limit(settings.cleanup_batch_size)
        )
        for row in res2.scalars().all():
            if row.idle_days is None:
                continue
            anchor = row.last_accessed_at or row.created_at
            if (now - anchor).days >= row.idle_days:
                rows.append(row)
        seen: set[str] = set()
        count = 0
        for row in rows:
            if row.id in seen:
                continue
            seen.add(row.id)
            provider = await db.get(StorageProvider, row.provider_id) if row.provider_id else None
            if provider:
                adapter = build_storage(provider)
                try:
                    await adapter.delete(key=row.storage_key)
                except Exception:
                    logger.exception("cleanup delete failed file_id=%s", row.id)
                    continue
            row.status = STATUS_EXPIRED
            row.deleted_at = now
            count += 1
        if count:
            await db.commit()
        return count


async def run() -> None:
    configure_logging()
    logger.info("storage-gateway worker started")
    while True:
        try:
            n = await cleanup_once()
            if n:
                logger.info("cleanup removed=%s", n)
        except Exception:
            logger.exception("cleanup loop error")
        try:
            async with SessionLocal() as db:
                c = await cleanup_upload_capabilities(db)
            if c:
                logger.info("upload_capability_cleanup count=%s", c)
        except Exception:
            logger.exception("upload_capability_cleanup_error")
        await asyncio.sleep(settings.cleanup_interval_seconds)


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
