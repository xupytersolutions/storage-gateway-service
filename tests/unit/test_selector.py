# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

import app.db.models as _models  # noqa: F401
from app.core.errors import AppError
from app.db.models import Application, FileObject, StorageProvider
from app.modules.files.selector import select_provider

_ = _models

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+asyncpg://zaid@/storage_gateway_test?host=/var/run/postgresql",
)


@pytest.fixture
async def db() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(DATABASE_URL, poolclass=NullPool)
    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with session_factory() as session:
        await session.execute(
            text(
                "TRUNCATE TABLE files, api_request_logs, api_keys, admin_sessions, applications, storage_providers, admins RESTART IDENTITY CASCADE"
            )
        )
        await session.commit()
        yield session
        await session.execute(
            text(
                "TRUNCATE TABLE files, api_request_logs, api_keys, admin_sessions, applications, storage_providers, admins RESTART IDENTITY CASCADE"
            )
        )
        await session.commit()
    await engine.dispose()


def _provider(
    *,
    id: str,
    name: str,
    priority: int = 100,
    max_file_size_bytes: int | None = None,
    max_total_bytes: int | None = None,
    health_status: str = "unknown",
) -> StorageProvider:
    now = datetime.now(UTC)
    return StorageProvider(
        id=id,
        name=name,
        type="filesystem",
        enabled=True,
        priority=priority,
        config={"base_path": "/tmp/x"},
        secrets_encrypted=None,
        max_file_size_bytes=max_file_size_bytes,
        max_total_bytes=max_total_bytes,
        health_status=health_status,
        last_health_at=None,
        created_at=now,
        updated_at=now,
    )


async def test_selects_highest_priority_eligible(db: AsyncSession) -> None:
    db.add(_provider(id="p2", name="b", priority=2))
    db.add(_provider(id="p1", name="a", priority=1))
    await db.commit()
    p = await select_provider(db, size_bytes=10, auto_switch=True)
    assert p.id == "p1"


async def test_skips_unhealthy_then_size(db: AsyncSession) -> None:
    db.add(_provider(id="p1", name="unhealthy", priority=1, health_status="unhealthy"))
    db.add(_provider(id="p2", name="small", priority=2, max_file_size_bytes=5))
    db.add(_provider(id="p3", name="ok", priority=3, max_file_size_bytes=100))
    await db.commit()
    p = await select_provider(db, size_bytes=10, auto_switch=True)
    assert p.id == "p3"


async def test_quota_exceeded(db: AsyncSession) -> None:
    now = datetime.now(UTC)
    db.add(
        Application(
            id="a1",
            name="A",
            slug="a",
            status="active",
            allow_public_files=False,
            created_at=now,
            updated_at=now,
        )
    )
    db.add(_provider(id="p1", name="full", priority=1, max_total_bytes=5))
    await db.flush()
    db.add(
        FileObject(
            id="f1",
            application_id="a1",
            provider_id="p1",
            provider_name="full",
            storage_key="k1",
            filename="f",
            content_type="text/plain",
            size_bytes=5,
            sha256="x",
            visibility="private",
            status="active",
            retention_mode="keep",
            created_at=now,
        )
    )
    await db.commit()
    with pytest.raises(AppError) as exc:
        await select_provider(db, size_bytes=1, auto_switch=True)
    assert exc.value.code == "PROVIDER_QUOTA_EXCEEDED"


async def test_file_too_large(db: AsyncSession) -> None:
    db.add(_provider(id="p1", name="small", priority=1, max_file_size_bytes=5))
    await db.commit()
    with pytest.raises(AppError) as exc:
        await select_provider(db, size_bytes=10, auto_switch=True)
    assert exc.value.code == "FILE_TOO_LARGE"
