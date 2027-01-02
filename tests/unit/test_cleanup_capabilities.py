# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false
import os
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.constants import UPLOAD_CAP_EXPIRED, UPLOAD_CAP_PENDING
from app.db.models import Application, StorageProvider, UploadCapability
from app.modules.files.cleanup_capabilities import cleanup_upload_capabilities

DB_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+asyncpg://zaid@/storage_gateway_test?host=/var/run/postgresql",
)


@pytest.fixture
async def session_factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(DB_URL, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        yield factory
    finally:
        await engine.dispose()


def _cap(cap_id: str, now: datetime, tmp: Path, key: str, **kw: object) -> UploadCapability:
    (tmp / key).write_bytes(b"x")
    base: dict[str, object] = dict(
        id=cap_id,
        application_id="cleanup-app",
        token_hash=f"hash-{cap_id}",
        status="pending",
        expires_at=now - timedelta(hours=1),
        max_size_bytes=1000,
        created_at=now,
        updated_at=now,
        staging_provider_id="cleanup-prov",
        staging_provider_name="local",
        staging_storage_key=key,
        lease_owner=None,
        lease_expires_at=None,
    )
    base.update(kw)
    return UploadCapability(**base)  # type: ignore[arg-type]


async def test_cleanup_capabilities_states(
    session_factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    now = datetime.now().astimezone()
    tmp = tmp_path / "store"
    tmp.mkdir()
    async with session_factory() as db:
        db.add(
            Application(
                id="cleanup-app",
                name="Cleanup",
                slug="cleanup",
                status="active",
                allow_public_files=False,
                created_at=now,
                updated_at=now,
            )
        )
        db.add(
            StorageProvider(
                id="cleanup-prov",
                name="cleanup-local",
                type="filesystem",
                enabled=True,
                priority=1,
                config={"base_path": str(tmp)},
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
        db.add_all(
            [
                _cap("cap-exp", now, tmp, "exp-key"),
                _cap(
                    "cap-lease",
                    now,
                    tmp,
                    "lease-key",
                    status="uploading",
                    expires_at=now + timedelta(hours=1),
                    lease_owner="o",
                    lease_expires_at=now - timedelta(minutes=1),
                ),
                _cap(
                    "cap-failed",
                    now,
                    tmp,
                    "failed-key",
                    status="failed",
                    expires_at=now + timedelta(hours=1),
                ),
                _cap(
                    "cap-both",
                    now,
                    tmp,
                    "both-key",
                    status="uploading",
                    lease_owner="o2",
                    lease_expires_at=now - timedelta(minutes=1),
                ),
            ]
        )
        await db.commit()

    async with session_factory() as db:
        count = await cleanup_upload_capabilities(db)
    assert count == 4, count

    for key in ("exp-key", "lease-key", "failed-key", "both-key"):
        assert not (tmp / key).exists(), key

    async with session_factory() as db:
        rows = {c.id: c for c in (await db.execute(select(UploadCapability))).scalars().all()}
    assert rows["cap-exp"].status == UPLOAD_CAP_EXPIRED
    assert rows["cap-exp"].staging_storage_key is None
    assert rows["cap-exp"].staging_provider_id is None
    assert rows["cap-lease"].status == UPLOAD_CAP_PENDING
    assert rows["cap-lease"].staging_storage_key is None
    assert rows["cap-failed"].status == "failed"
    assert rows["cap-failed"].staging_storage_key is None
    assert rows["cap-both"].status == UPLOAD_CAP_EXPIRED

    async with session_factory() as db:
        assert await cleanup_upload_capabilities(db) == 0
