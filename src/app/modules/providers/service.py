import json
from typing import cast

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import decrypt_secret, encrypt_secret
from app.core.errors import AppError
from app.core.logging import logger
from app.db.models import StorageProvider
from app.modules.providers.schemas import ProviderCreate, ProviderUpdate
from app.shared.ids import new_id
from app.shared.pagination import PageParams, sort_spec
from app.shared.time import utc_now


async def list_providers(
    db: AsyncSession,
    *,
    page: PageParams,
    provider_type: str | None = None,
    enabled: bool | None = None,
) -> tuple[list[StorageProvider], int]:
    search = page.search
    provider_type = provider_type or page.filters.get("type")
    enabled_raw = page.filters.get("enabled")
    if enabled is None and enabled_raw is not None:
        enabled = enabled_raw.lower() in {"true", "1", "yes"}
    stmt = select(StorageProvider)
    count_stmt = select(func.count()).select_from(StorageProvider)
    if search:
        pattern = f"%{search.strip()}%"
        condition = StorageProvider.name.ilike(pattern)
        stmt = stmt.where(condition)
        count_stmt = count_stmt.where(condition)
    if provider_type:
        stmt = stmt.where(StorageProvider.type == provider_type)
        count_stmt = count_stmt.where(StorageProvider.type == provider_type)
    if enabled is not None:
        stmt = stmt.where(StorageProvider.enabled == enabled)
        count_stmt = count_stmt.where(StorageProvider.enabled == enabled)
    total = int(await db.scalar(count_stmt) or 0)
    columns = {
        "priority": StorageProvider.priority,
        "name": StorageProvider.name,
        "type": StorageProvider.type,
        "enabled": StorageProvider.enabled,
        "created_at": StorageProvider.created_at,
        "updated_at": StorageProvider.updated_at,
    }
    field, descending = sort_spec(
        page, default="priority", allowed=set(columns), default_desc=False
    )
    column = columns.get(field, StorageProvider.priority)
    ordering = column.desc() if descending else column.asc()
    res = await db.execute(stmt.order_by(ordering).offset(page.skip).limit(page.limit))
    return list(res.scalars().all()), total


async def get_provider(db: AsyncSession, provider_id: str) -> StorageProvider:
    p = await db.get(StorageProvider, provider_id)
    if not p:
        raise AppError("PROVIDER_NOT_FOUND")
    return p


async def create_provider(db: AsyncSession, payload: ProviderCreate) -> StorageProvider:
    exists = await db.scalar(
        select(StorageProvider.id).where(StorageProvider.name == (payload.name or "").strip())
    )
    if exists:
        raise AppError("PROVIDER_NAME_CONFLICT")
    now = utc_now()
    p = StorageProvider(
        id=new_id(),
        name=(payload.name or "").strip(),
        type=payload.type,
        enabled=payload.enabled,
        priority=payload.priority,
        config=payload.config,
        secrets_encrypted=encrypt_secret(json.dumps(payload.secrets)) if payload.secrets else None,
        max_file_size_bytes=payload.max_file_size_bytes,
        max_total_bytes=payload.max_total_bytes,
        health_status="unknown",
        created_at=now,
        updated_at=now,
    )
    db.add(p)
    await db.commit()
    await db.refresh(p)
    logger.info("provider_created provider_id=%s name=%s type=%s", p.id, p.name, p.type)
    return p


async def update_provider(
    db: AsyncSession, provider_id: str, payload: ProviderUpdate
) -> StorageProvider:
    p = await get_provider(db, provider_id)
    if payload.name is not None:
        new_name = payload.name.strip()
        exists = await db.scalar(
            select(StorageProvider.id).where(
                StorageProvider.name == new_name, StorageProvider.id != p.id
            )
        )
        if exists:
            raise AppError("PROVIDER_NAME_CONFLICT")
        p.name = new_name
    if payload.enabled is not None:
        p.enabled = payload.enabled
    if payload.priority is not None:
        p.priority = payload.priority
    if payload.config is not None:
        p.config = payload.config
    if payload.secrets is not None:
        p.secrets_encrypted = encrypt_secret(json.dumps(payload.secrets))
    if payload.max_file_size_bytes is not None:
        p.max_file_size_bytes = payload.max_file_size_bytes
    if payload.max_total_bytes is not None:
        p.max_total_bytes = payload.max_total_bytes
    p.updated_at = utc_now()
    await db.commit()
    await db.refresh(p)
    logger.info("provider_updated provider_id=%s name=%s", p.id, p.name)
    return p


def provider_secrets(provider: StorageProvider) -> dict[str, str]:
    if not provider.secrets_encrypted:
        return {}
    raw = decrypt_secret(provider.secrets_encrypted)
    data_obj: object = json.loads(raw)
    if not isinstance(data_obj, dict):
        return {}
    out: dict[str, str] = {}
    data_map = cast(dict[object, object], data_obj)
    for k, v in data_map.items():
        out[str(k)] = str(v)
    return out


async def mark_provider_health(
    db: AsyncSession, provider: StorageProvider, *, healthy: bool
) -> StorageProvider:
    provider.health_status = "healthy" if healthy else "unhealthy"
    provider.last_health_at = utc_now()
    provider.updated_at = utc_now()
    await db.commit()
    await db.refresh(provider)
    logger.info(
        "provider_health_checked provider_id=%s name=%s status=%s",
        provider.id,
        provider.name,
        provider.health_status,
    )
    return provider


async def check_provider_health(db: AsyncSession, provider_id: str) -> StorageProvider:
    from app.modules.files.storage.factory import build_storage

    provider = await get_provider(db, provider_id)
    try:
        adapter = build_storage(provider)
        healthy = bool(await adapter.health_check())
    except Exception:
        logger.warning("provider_health_error provider_id=%s name=%s", provider.id, provider.name)
        healthy = False
    return await mark_provider_health(db, provider, healthy=healthy)
