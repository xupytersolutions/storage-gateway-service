from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import STATUS_ACTIVE
from app.core.errors import AppError
from app.core.logging import logger
from app.db.models import FileObject, StorageProvider


@dataclass(frozen=True)
class SelectionDecision:
    provider: StorageProvider | None
    reason: str


async def provider_used_bytes(db: AsyncSession, provider_id: str) -> int:
    res = await db.execute(
        select(func.coalesce(func.sum(FileObject.size_bytes), 0)).where(
            FileObject.provider_id == provider_id, FileObject.status == STATUS_ACTIVE
        )
    )
    return int(res.scalar_one() or 0)


async def list_candidate_providers(
    db: AsyncSession, *, include_unhealthy: bool
) -> list[StorageProvider]:
    stmt = select(StorageProvider).where(StorageProvider.enabled.is_(True))
    if not include_unhealthy:
        stmt = stmt.where(StorageProvider.health_status != "unhealthy")
    res = await db.execute(
        stmt.order_by(StorageProvider.priority.asc(), StorageProvider.created_at.asc())
    )
    return list(res.scalars().all())


async def select_provider(
    db: AsyncSession, *, size_bytes: int, auto_switch: bool, exclude_ids: set[str] | None = None
) -> StorageProvider:
    excluded = exclude_ids or set()
    providers = await list_candidate_providers(db, include_unhealthy=False)
    any_enabled = await db.scalar(
        select(func.count()).select_from(StorageProvider).where(StorageProvider.enabled.is_(True))
    )
    if not any_enabled:
        raise AppError("PROVIDER_NOT_CONFIGURED")

    quota_blocked = False
    too_large_for_all = True
    saw_candidate = False
    for provider in providers:
        if provider.id in excluded:
            continue
        saw_candidate = True
        if provider.max_file_size_bytes is not None and size_bytes > provider.max_file_size_bytes:
            logger.info(
                "provider_skip reason=file_too_large provider_id=%s provider=%s size=%s limit=%s",
                provider.id,
                provider.name,
                size_bytes,
                provider.max_file_size_bytes,
            )
            continue
        too_large_for_all = False
        used = await provider_used_bytes(db, provider.id)
        if provider.max_total_bytes is not None and used + size_bytes > provider.max_total_bytes:
            quota_blocked = True
            logger.info(
                "provider_skip reason=quota provider_id=%s provider=%s used=%s size=%s limit=%s",
                provider.id,
                provider.name,
                used,
                size_bytes,
                provider.max_total_bytes,
            )
            continue
        logger.info(
            "provider_selected provider_id=%s provider=%s size=%s auto_switch=%s",
            provider.id,
            provider.name,
            size_bytes,
            auto_switch,
        )
        return provider

    if quota_blocked:
        raise AppError("PROVIDER_QUOTA_EXCEEDED")
    if too_large_for_all and saw_candidate:
        raise AppError("FILE_TOO_LARGE")
    raise AppError("PROVIDER_UNAVAILABLE")
