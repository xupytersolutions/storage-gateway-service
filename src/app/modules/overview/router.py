from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import STATUS_ACTIVE
from app.db.models import ApiKey, Application, FileObject, StorageProvider
from app.db.session import get_db_session
from app.modules.auth.service import current_admin
from app.shared.envelope import envelope

router = APIRouter(prefix="/admin/overview", tags=["admin-overview"])


@router.get("")
async def overview(
    request: Request,
    skip: int = 0,
    limit: int = 50,
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    await current_admin(db, request)
    skip = max(0, skip)
    limit = min(max(1, limit), 100)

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

    by_provider_total = len(by_provider)
    by_application_total = len(by_application)
    return envelope(
        request,
        {
            "totals": {
                "files": int(total_files or 0),
                "bytes": int(total_bytes or 0),
                "applications": int(total_apps or 0),
                "active_api_keys": int(total_keys or 0),
                "providers": int(total_providers or 0),
            },
            "by_provider": by_provider[skip : skip + limit],
            "by_application": by_application[skip : skip + limit],
            "by_provider_total": by_provider_total,
            "by_application_total": by_application_total,
        },
        total=by_application_total,
        skip=skip,
        limit=limit,
    )
