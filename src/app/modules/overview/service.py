from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import STATUS_ACTIVE
from app.db.models import ApiKey, Application, FileObject, StorageProvider


async def get_overview_totals(db: AsyncSession) -> dict[str, int]:
    total_files = await db.scalar(
        select(func.count()).select_from(FileObject).where(FileObject.status == STATUS_ACTIVE)
    )
    total_bytes = await db.scalar(
        select(func.coalesce(func.sum(FileObject.size_bytes), 0)).where(
            FileObject.status == STATUS_ACTIVE
        )
    )
    total_apps = await db.scalar(select(func.count()).select_from(Application))
    total_keys = await db.scalar(
        select(func.count()).select_from(ApiKey).where(ApiKey.status == STATUS_ACTIVE)
    )
    total_providers = await db.scalar(select(func.count()).select_from(StorageProvider))
    return {
        "files": int(total_files or 0),
        "bytes": int(total_bytes or 0),
        "applications": int(total_apps or 0),
        "active_api_keys": int(total_keys or 0),
        "providers": int(total_providers or 0),
    }


async def list_provider_usage(db: AsyncSession) -> list[dict[str, object]]:
    prov_rows = (
        (await db.execute(select(StorageProvider).order_by(StorageProvider.priority.asc())))
        .scalars()
        .all()
    )
    by_provider: list[dict[str, object]] = []
    for p in prov_rows:
        used = await db.scalar(
            select(func.coalesce(func.sum(FileObject.size_bytes), 0)).where(
                FileObject.provider_id == p.id, FileObject.status == STATUS_ACTIVE
            )
        )
        files = await db.scalar(
            select(func.count())
            .select_from(FileObject)
            .where(FileObject.provider_id == p.id, FileObject.status == STATUS_ACTIVE)
        )
        used_i = int(used or 0)
        by_provider.append(
            {
                "id": p.id,
                "name": p.name,
                "type": p.type,
                "enabled": p.enabled,
                "priority": p.priority,
                "max_file_size_bytes": p.max_file_size_bytes,
                "max_total_bytes": p.max_total_bytes,
                "used_bytes": used_i,
                "remaining_bytes": (p.max_total_bytes - used_i)
                if p.max_total_bytes is not None
                else None,
                "files_count": int(files or 0),
                "health_status": p.health_status,
            }
        )
    return by_provider


async def list_application_usage(db: AsyncSession) -> list[dict[str, object]]:
    app_rows = (
        (await db.execute(select(Application).order_by(Application.created_at.desc())))
        .scalars()
        .all()
    )
    by_application: list[dict[str, object]] = []
    for a in app_rows:
        used = await db.scalar(
            select(func.coalesce(func.sum(FileObject.size_bytes), 0)).where(
                FileObject.application_id == a.id, FileObject.status == STATUS_ACTIVE
            )
        )
        files = await db.scalar(
            select(func.count())
            .select_from(FileObject)
            .where(FileObject.application_id == a.id, FileObject.status == STATUS_ACTIVE)
        )
        last_upload = await db.scalar(
            select(func.max(FileObject.created_at)).where(
                FileObject.application_id == a.id, FileObject.status == STATUS_ACTIVE
            )
        )
        keys = await db.scalar(
            select(func.count())
            .select_from(ApiKey)
            .where(ApiKey.application_id == a.id, ApiKey.status == STATUS_ACTIVE)
        )
        by_application.append(
            {
                "id": a.id,
                "name": a.name,
                "slug": a.slug,
                "files_count": int(files or 0),
                "used_bytes": int(used or 0),
                "last_upload_at": last_upload,
                "keys_count": int(keys or 0),
            }
        )
    return by_application


async def get_overview(db: AsyncSession, *, skip: int, limit: int) -> tuple[dict[str, object], int]:
    totals = await get_overview_totals(db)
    by_provider = await list_provider_usage(db)
    by_application = await list_application_usage(db)
    by_provider_total = len(by_provider)
    by_application_total = len(by_application)
    payload: dict[str, object] = {
        "totals": totals,
        "by_provider": by_provider[skip : skip + limit],
        "by_application": by_application[skip : skip + limit],
        "by_provider_total": by_provider_total,
        "by_application_total": by_application_total,
    }
    return payload, by_application_total
