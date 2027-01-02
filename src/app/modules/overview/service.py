from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import SERVICE_NAME, STATUS_ACTIVE
from app.core.errors import AppError
from app.db.models import ApiKey, Application, FileObject, StorageProvider
from app.modules.overview.analytics import (
    empty_metrics,
    request_metrics,
    request_metrics_by_application,
)
from app.modules.overview.period import period_payload


async def get_overview_totals(
    db: AsyncSession, *, start: datetime, end: datetime
) -> dict[str, object]:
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
    metrics = await request_metrics(db, start=start, end=end)
    return {
        "files": int(total_files or 0),
        "bytes": int(total_bytes or 0),
        "applications": int(total_apps or 0),
        "active_api_keys": int(total_keys or 0),
        "providers": int(total_providers or 0),
        **metrics,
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


async def application_details(db: AsyncSession, application_id: str) -> dict[str, object]:
    used = await db.scalar(
        select(func.coalesce(func.sum(FileObject.size_bytes), 0)).where(
            FileObject.application_id == application_id, FileObject.status == STATUS_ACTIVE
        )
    )
    files = await db.scalar(
        select(func.count())
        .select_from(FileObject)
        .where(FileObject.application_id == application_id, FileObject.status == STATUS_ACTIVE)
    )
    last_upload = await db.scalar(
        select(func.max(FileObject.created_at)).where(
            FileObject.application_id == application_id,
            FileObject.status == STATUS_ACTIVE,
        )
    )
    keys = await db.scalar(
        select(func.count())
        .select_from(ApiKey)
        .where(ApiKey.application_id == application_id, ApiKey.status == STATUS_ACTIVE)
    )
    return {
        "files_count": int(files or 0),
        "used_bytes": int(used or 0),
        "last_upload_at": last_upload,
        "keys_count": int(keys or 0),
    }


async def list_application_usage(
    db: AsyncSession, *, start: datetime, end: datetime
) -> list[dict[str, object]]:
    app_rows = (await db.execute(select(Application))).scalars().all()
    metrics_map = await request_metrics_by_application(db, start=start, end=end)
    by_application: list[dict[str, object]] = []
    for a in app_rows:
        details = await application_details(db, a.id)
        metrics = metrics_map.get(a.id, empty_metrics())
        by_application.append(
            {
                "id": a.id,
                "name": a.name,
                "slug": a.slug,
                **details,
                **metrics,
            }
        )
    by_application.sort(
        key=lambda row: (-int(row["requests"]), str(row["name"])),  # type: ignore[arg-type]
    )
    return by_application


async def get_overview(
    db: AsyncSession,
    *,
    skip: int,
    limit: int,
    start: datetime,
    end: datetime,
) -> tuple[dict[str, object], int]:
    totals = await get_overview_totals(db, start=start, end=end)
    by_provider = await list_provider_usage(db)
    by_application = await list_application_usage(db, start=start, end=end)
    by_provider_total = len(by_provider)
    by_application_total = len(by_application)
    payload: dict[str, object] = {
        "service": SERVICE_NAME,
        "period": period_payload(start, end),
        "totals": totals,
        "by_provider": by_provider[skip : skip + limit],
        "by_application": by_application[skip : skip + limit],
        "by_provider_total": by_provider_total,
        "by_application_total": by_application_total,
    }
    return payload, by_application_total


async def get_application_overview(
    db: AsyncSession,
    *,
    application_id: str,
    start: datetime,
    end: datetime,
) -> dict[str, object]:
    app = await db.get(Application, application_id)
    if not app:
        raise AppError("APPLICATION_NOT_FOUND")
    metrics = await request_metrics(db, start=start, end=end, application_id=application_id)
    details = await application_details(db, application_id)
    return {
        "service": SERVICE_NAME,
        "application": {"id": app.id, "name": app.name, "slug": app.slug},
        "period": period_payload(start, end),
        "totals": metrics,
        "details": details,
    }
