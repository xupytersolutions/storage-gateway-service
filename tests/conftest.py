# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false
import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from typing import Any, cast

os.environ.setdefault(
    "DATABASE_URL",
    os.getenv(
        "TEST_DATABASE_URL",
        "postgresql+asyncpg://zaid@/storage_gateway_test?host=/var/run/postgresql",
    ),
)
os.environ.setdefault("ENCRYPTION_SECRET", "test-secret-32-characters-minimum!!")
os.environ.setdefault("APP_ENV", "test")

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

import app.db.models as _models  # noqa: F401
from app.core.config import settings
from app.db.base import Base
from app.db.session import get_db_session
from app.main import app

_ = _models

TEST_DATABASE_URL = os.getenv(
    "TEST_DATABASE_URL",
    "postgresql+asyncpg://zaid@/storage_gateway_test?host=/var/run/postgresql",
)
ADMIN_EMAIL = "admin@example.com"
ADMIN_PASSWORD = "a-strong-password-12plus"
_TABLES = "files, api_keys, admin_sessions, applications, storage_providers, admins"


@pytest.fixture(scope="session", autouse=True)
def _schema() -> None:
    async def setup() -> None:
        engine = create_async_engine(TEST_DATABASE_URL, poolclass=NullPool)
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.drop_all)
            await connection.run_sync(Base.metadata.create_all)
        await engine.dispose()

    asyncio.run(setup())


@pytest.fixture
def client() -> Iterator[TestClient]:
    engine = create_async_engine(TEST_DATABASE_URL, poolclass=NullPool)
    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async def override_session() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    async def reset() -> None:
        async with engine.begin() as connection:
            await connection.execute(text(f"TRUNCATE TABLE {_TABLES} RESTART IDENTITY CASCADE"))

    app.dependency_overrides[get_db_session] = override_session
    asyncio.run(reset())
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.pop(get_db_session, None)
        asyncio.run(engine.dispose())


@pytest.fixture
def admin_client(client: TestClient) -> tuple[TestClient, dict[str, str]]:
    response: Response = client.post(
        f"{settings.api_prefix}/admin/bootstrap",
        json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD},
    )
    assert response.status_code == 201
    session_resp: Response = client.get(f"{settings.api_prefix}/admin/session")
    assert session_resp.status_code == 200
    csrf = str(client.cookies.get("sg_admin_csrf", ""))
    return client, {"X-CSRF-Token": csrf}


@pytest.fixture
def app_context(
    admin_client: tuple[TestClient, dict[str, str]],
) -> tuple[TestClient, dict[str, str], dict[str, Any], dict[str, Any]]:
    client, admin_headers = admin_client
    app_response: Response = client.post(
        f"{settings.api_prefix}/admin/applications",
        json={"name": "Tenant App", "allow_public_files": False},
        headers=admin_headers,
    )
    assert app_response.status_code == 201
    app_body = cast(dict[str, Any], app_response.json())
    application = cast(dict[str, Any], app_body["data"])
    key_response: Response = client.post(
        f"{settings.api_prefix}/admin/applications/{application['id']}/keys",
        json={"name": "primary", "scopes": ["files:read", "files:write", "files:delete"]},
        headers=admin_headers,
    )
    assert key_response.status_code == 201
    key_body = cast(dict[str, Any], key_response.json())
    key = cast(dict[str, Any], key_body["data"])
    return client, admin_headers, application, key
