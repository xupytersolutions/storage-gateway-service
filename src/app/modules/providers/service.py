import json

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import decrypt_secret, encrypt_secret
from app.core.errors import AppError
from app.db.models import StorageProvider
from app.shared.ids import new_id
from app.shared.time import utc_now


def _dump(provider: StorageProvider) -> StorageProvider:
    return provider


async def list_providers(db: AsyncSession) -> list[StorageProvider]:
    res = await db.execute(
        select(StorageProvider).order_by(
            StorageProvider.priority.asc(), StorageProvider.created_at.asc()
        )
    )
    return list(res.scalars().all())


async def get_provider(db: AsyncSession, provider_id: str) -> StorageProvider:
    p = await db.get(StorageProvider, provider_id)
    if not p:
        raise AppError("PROVIDER_NOT_FOUND")
    return p


async def create_provider(db: AsyncSession, payload) -> StorageProvider:
    exists = await db.scalar(
        select(StorageProvider.id).where(StorageProvider.name == payload.name.strip())
    )
    if exists:
        raise AppError("PROVIDER_NAME_CONFLICT")
    now = utc_now()
    p = StorageProvider(
        id=new_id(),
        name=payload.name.strip(),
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
    return p


async def update_provider(db: AsyncSession, provider_id: str, payload) -> StorageProvider:
    p = await get_provider(db, provider_id)
    if payload.name is not None:
        exists = await db.scalar(
            select(StorageProvider.id).where(
                StorageProvider.name == payload.name.strip(), StorageProvider.id != p.id
            )
        )
        if exists:
            raise AppError("PROVIDER_NAME_CONFLICT")
        p.name = payload.name.strip()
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
    return p


def provider_secrets(provider: StorageProvider) -> dict[str, str]:
    if not provider.secrets_encrypted:
        return {}
    raw = decrypt_secret(provider.secrets_encrypted)
    data = json.loads(raw)
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
