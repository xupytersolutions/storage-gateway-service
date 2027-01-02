# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

import app.db.models as _models  # noqa: F401
from app.core.constants import STATUS_ACTIVE, STATUS_EXPIRED
from app.db.models import Application, FileObject, StorageProvider
from app.worker import cleanup_once

_ = _models

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+asyncpg://zaid@/storage_gateway_test?host=/var/run/postgresql",
)


@pytest.fixture
async def db_factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(DATABASE_URL, poolclass=NullPool)
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with Session() as session:
        await session.execute(
            text(
                "TRUNCATE TABLE files, api_request_logs, api_keys, admin_sessions, applications, storage_providers, admins RESTART IDENTITY CASCADE"
            )
        )
        await session.commit()
    try:
        yield Session
    finally:
        async with Session() as session:
            await session.execute(
                text(
                    "TRUNCATE TABLE files, api_request_logs, api_keys, admin_sessions, applications, storage_providers, admins RESTART IDENTITY CASCADE"
                )
            )
            await session.commit()
        await engine.dispose()


async def test_cleanup_expires_and_deletes_object(
    db_factory: async_sessionmaker[AsyncSession], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.worker as worker

    monkeypatch.setattr(worker, "SessionLocal", db_factory)
    now = datetime.now(UTC)
    p = tmp_path / "store"
    p.mkdir()
    blob = p / "k1"
    blob.write_bytes(b"hello")
    async with db_factory() as db:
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
        db.add(
            StorageProvider(
                id="p1",
                name="local",
                type="filesystem",
                enabled=True,
                priority=1,
                config={"base_path": str(p)},
                secrets_encrypted=None,
                max_file_size_bytes=None,
                max_total_bytes=None,
                health_status="unknown",
                last_health_at=None,
                created_at=now,
                updated_at=now,
            )
        )
        await db.flush()
        db.add(
            FileObject(
                id="f1",
                application_id="a1",
                provider_id="p1",
                provider_name="local",
                storage_key="k1",
                filename="a.txt",
                content_type="text/plain",
                size_bytes=5,
                sha256="x",
                visibility="private",
                status=STATUS_ACTIVE,
                retention_mode="expires_at",
                expires_at=now - timedelta(seconds=1),
                idle_days=None,
                last_accessed_at=None,
                created_at=now - timedelta(days=1),
                deleted_at=None,
            )
        )
        await db.commit()

    n = await cleanup_once()
    assert n == 1
    assert not blob.exists()

    async with db_factory() as db:
        row = await db.get(FileObject, "f1")
        assert row is not None
        assert row.status == STATUS_EXPIRED
        assert row.deleted_at is not None
