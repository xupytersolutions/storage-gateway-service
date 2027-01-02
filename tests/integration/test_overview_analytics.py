# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false
import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import settings
from app.db.models import ApiRequestLog, FileObject
from app.shared.ids import new_id


def _create_app(client: TestClient, headers: dict[str, str], name: str) -> dict[str, Any]:
    response = client.post(
        f"{settings.api_prefix}/admin/applications",
        json={"name": name, "allow_public_files": False},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return cast(dict[str, Any], response.json()["data"])


def _create_key(
    client: TestClient, headers: dict[str, str], app_id: str, scopes: list[str]
) -> dict[str, Any]:
    response = client.post(
        f"{settings.api_prefix}/admin/applications/{app_id}/keys",
        json={"name": "k", "scopes": scopes},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return cast(dict[str, Any], response.json()["data"])


def _session_factory() -> tuple[Any, async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    return engine, factory


async def _insert_logs(rows: list[dict[str, Any]]) -> None:
    engine, factory = _session_factory()
    async with factory() as db:
        for row in rows:
            db.add(
                ApiRequestLog(
                    id=new_id(),
                    application_id=row.get("application_id"),
                    method=str(row.get("method", "GET")),
                    path=str(row.get("path", "/api/v1/files")),
                    status_code=int(row["status_code"]),
                    latency_ms=float(row["latency_ms"]),
                    request_id=row.get("request_id"),
                    created_at=row["created_at"],
                )
            )
        await db.commit()
    await engine.dispose()


async def _insert_file(
    *, application_id: str, file_id: str, size_bytes: int, created_at: datetime
) -> None:
    engine, factory = _session_factory()
    async with factory() as db:
        db.add(
            FileObject(
                id=file_id,
                application_id=application_id,
                provider_id=None,
                provider_name="local",
                storage_key=f"key-{file_id}",
                filename=f"{file_id}.txt",
                content_type="text/plain",
                size_bytes=size_bytes,
                sha256="x",
                visibility="private",
                status="active",
                retention_mode="keep",
                created_at=created_at,
            )
        )
        await db.commit()
    await engine.dispose()


async def _clear_logs() -> None:
    engine, factory = _session_factory()
    async with factory() as db:
        await db.execute(delete(ApiRequestLog))
        await db.commit()
    await engine.dispose()


async def _fetch_logs(path: str | None = None) -> list[dict[str, Any]]:
    engine, factory = _session_factory()
    async with factory() as db:
        stmt = select(ApiRequestLog)
        if path is not None:
            stmt = stmt.where(ApiRequestLog.path == path)
        rows = (await db.execute(stmt)).scalars().all()
        result = [
            {
                "application_id": row.application_id,
                "method": row.method,
                "path": row.path,
                "status_code": row.status_code,
                "latency_ms": row.latency_ms,
                "request_id": row.request_id,
                "created_at": row.created_at,
            }
            for row in rows
        ]
    await engine.dispose()
    return result


def test_overview_endpoints_require_admin(client: TestClient) -> None:
    overview = client.get(f"{settings.api_prefix}/admin/overview")
    assert overview.status_code == 401
    assert overview.json()["data"]["errors"][0]["code"] == "UNAUTHORIZED"
    single = client.get(f"{settings.api_prefix}/admin/overview/applications/missing")
    assert single.status_code == 401
    assert single.json()["data"]["errors"][0]["code"] == "UNAUTHORIZED"


def test_overview_default_empty_window_and_legacy_fields(
    admin_client: tuple[TestClient, dict[str, str]],
) -> None:
    client, headers = admin_client
    app = _create_app(client, headers, "Empty Analytics App")
    asyncio.run(_clear_logs())
    response = client.get(f"{settings.api_prefix}/admin/overview", headers=headers)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["service"] == "storage-gateway-service"
    start = datetime.fromisoformat(data["period"]["from"])
    end = datetime.fromisoformat(data["period"]["to"])
    assert start.tzinfo is not None and end.tzinfo is not None
    assert timedelta(hours=23, minutes=59) < end - start <= timedelta(hours=24)
    totals = data["totals"]
    legacy_totals = {"files", "bytes", "applications", "active_api_keys", "providers"}
    assert legacy_totals <= set(totals.keys())
    assert totals["requests"] == 0
    assert totals["server_errors"] == 0
    assert totals["rate_limited"] == 0
    assert totals["error_rate"] == 0
    assert totals["avg_latency_ms"] == 0
    assert totals["p95_latency_ms"] is None
    assert {"by_provider", "by_application", "by_provider_total", "by_application_total"} <= set(
        data.keys()
    )
    assert data["by_application_total"] == 1
    row = data["by_application"][0]
    assert row["id"] == app["id"]
    assert {"files_count", "used_bytes", "last_upload_at", "keys_count"} <= set(row.keys())
    assert {"requests", "server_errors", "rate_limited", "error_rate"} <= set(row.keys())
    assert {"avg_latency_ms", "p95_latency_ms"} <= set(row.keys())
    assert row["requests"] == 0


def test_overview_window_filtering(admin_client: tuple[TestClient, dict[str, str]]) -> None:
    client, headers = admin_client
    app = _create_app(client, headers, "Window App")
    base = datetime(2026, 1, 1, 10, 0, tzinfo=UTC)
    rows = [
        {
            "application_id": app["id"],
            "status_code": 200,
            "latency_ms": 5,
            "created_at": base - timedelta(seconds=1),
        },
        {"application_id": app["id"], "status_code": 200, "latency_ms": 10, "created_at": base},
        {
            "application_id": app["id"],
            "status_code": 200,
            "latency_ms": 20,
            "created_at": base + timedelta(minutes=30),
        },
        {
            "application_id": app["id"],
            "status_code": 200,
            "latency_ms": 30,
            "created_at": base + timedelta(hours=1, seconds=1),
        },
    ]
    asyncio.run(_insert_logs(rows))
    params = {"from": "2026-01-01T10:00:00Z", "to": "2026-01-01T11:00:00Z"}
    response = client.get(f"{settings.api_prefix}/admin/overview", params=params, headers=headers)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["totals"]["requests"] == 2
    assert data["totals"]["avg_latency_ms"] == 15
    assert data["by_application"][0]["requests"] == 2


def test_overview_request_metrics_and_application_sorting(
    admin_client: tuple[TestClient, dict[str, str]],
) -> None:
    client, headers = admin_client
    alpha = _create_app(client, headers, "Alpha")
    gamma = _create_app(client, headers, "Gamma")
    _create_app(client, headers, "Zeta")
    base = datetime(2026, 2, 1, 10, 0, tzinfo=UTC)
    asyncio.run(
        _insert_file(application_id=alpha["id"], file_id="f-alpha", size_bytes=123, created_at=base)
    )
    asyncio.run(
        _insert_file(application_id=gamma["id"], file_id="f-gamma", size_bytes=456, created_at=base)
    )
    rows: list[dict[str, Any]] = []
    statuses = [200, 429, 500, 503, 200]
    latencies = [10, 20, 30, 40, 50]
    for status, latency in zip(statuses, latencies, strict=True):
        rows.append(
            {
                "application_id": alpha["id"],
                "status_code": status,
                "latency_ms": latency,
                "created_at": base,
            }
        )
    rows.append(
        {"application_id": gamma["id"], "status_code": 200, "latency_ms": 12, "created_at": base}
    )
    asyncio.run(_insert_logs(rows))
    params = {"from": "2026-02-01T10:00:00Z", "to": "2026-02-01T11:00:00Z"}
    response = client.get(f"{settings.api_prefix}/admin/overview", params=params, headers=headers)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    totals = data["totals"]
    assert totals["requests"] == 6
    assert totals["server_errors"] == 2
    assert totals["rate_limited"] == 1
    assert totals["error_rate"] == pytest.approx(2 / 6)
    assert totals["avg_latency_ms"] == pytest.approx(162 / 6, abs=0.01)
    assert totals["p95_latency_ms"] is not None
    assert totals["p95_latency_ms"] > 40
    names = [row["name"] for row in data["by_application"]]
    assert names == ["Alpha", "Gamma", "Zeta"]
    alpha_row = data["by_application"][0]
    assert alpha_row["requests"] == 5
    assert alpha_row["server_errors"] == 2
    assert alpha_row["rate_limited"] == 1
    assert alpha_row["error_rate"] == pytest.approx(0.4)
    assert alpha_row["avg_latency_ms"] == 30
    assert alpha_row["p95_latency_ms"] == 48
    assert alpha_row["files_count"] == 1
    assert alpha_row["used_bytes"] == 123
    assert alpha_row["last_upload_at"] is not None
    gamma_row = data["by_application"][1]
    assert gamma_row["requests"] == 1
    assert gamma_row["used_bytes"] == 456
    zeta_row = data["by_application"][2]
    assert zeta_row["requests"] == 0
    assert zeta_row["p95_latency_ms"] is None

    paged = client.get(
        f"{settings.api_prefix}/admin/overview",
        params={**params, "skip": 1, "limit": 1},
        headers=headers,
    )
    assert paged.status_code == 200, paged.text
    paged_data = paged.json()["data"]
    assert [row["name"] for row in paged_data["by_application"]] == ["Gamma"]
    assert paged_data["by_application_total"] == 3
    assert paged.json()["meta"]["total"] == 3
    assert paged.json()["meta"]["skip"] == 1
    assert paged.json()["meta"]["limit"] == 1


def test_single_application_overview_and_404(
    admin_client: tuple[TestClient, dict[str, str]],
) -> None:
    client, headers = admin_client
    app = _create_app(client, headers, "Single App")
    _create_key(client, headers, str(app["id"]), ["files:read"])
    base = datetime(2026, 3, 1, 10, 0, tzinfo=UTC)
    asyncio.run(
        _insert_file(
            application_id=str(app["id"]), file_id="f-single", size_bytes=99, created_at=base
        )
    )
    asyncio.run(
        _insert_logs(
            [
                {
                    "application_id": app["id"],
                    "status_code": 200,
                    "latency_ms": 10,
                    "created_at": base,
                },
                {
                    "application_id": app["id"],
                    "status_code": 500,
                    "latency_ms": 30,
                    "created_at": base,
                },
            ]
        )
    )
    params = {"from": "2026-03-01T10:00:00Z", "to": "2026-03-01T11:00:00Z"}
    response = client.get(
        f"{settings.api_prefix}/admin/overview/applications/{app['id']}",
        params=params,
        headers=headers,
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["service"] == "storage-gateway-service"
    assert data["application"] == {
        "id": app["id"],
        "name": "Single App",
        "slug": app["slug"],
    }
    assert data["period"]["from"] == "2026-03-01T10:00:00+00:00"
    assert data["period"]["to"] == "2026-03-01T11:00:00+00:00"
    totals = data["totals"]
    assert totals["requests"] == 2
    assert totals["server_errors"] == 1
    assert totals["rate_limited"] == 0
    assert totals["error_rate"] == pytest.approx(0.5)
    assert totals["avg_latency_ms"] == 20
    assert totals["p95_latency_ms"] == 29
    details = data["details"]
    assert details["files_count"] == 1
    assert details["used_bytes"] == 99
    assert details["last_upload_at"] is not None
    assert details["keys_count"] == 1

    missing = client.get(
        f"{settings.api_prefix}/admin/overview/applications/missing-app", headers=headers
    )
    assert missing.status_code == 404
    assert missing.json()["data"]["errors"][0]["code"] == "APPLICATION_NOT_FOUND"


def test_overview_invalid_period_returns_422(
    admin_client: tuple[TestClient, dict[str, str]],
) -> None:
    client, headers = admin_client
    app = _create_app(client, headers, "Invalid Period App")
    params = {"from": "2026-01-02T00:00:00Z", "to": "2026-01-01T00:00:00Z"}
    overview = client.get(f"{settings.api_prefix}/admin/overview", params=params, headers=headers)
    assert overview.status_code == 422
    assert overview.json()["data"]["errors"][0]["code"] == "VALIDATION_ERROR"
    single = client.get(
        f"{settings.api_prefix}/admin/overview/applications/{app['id']}",
        params=params,
        headers=headers,
    )
    assert single.status_code == 422
    assert single.json()["data"]["errors"][0]["code"] == "VALIDATION_ERROR"
    malformed = client.get(
        f"{settings.api_prefix}/admin/overview",
        params={"from": "not-a-date"},
        headers=headers,
    )
    assert malformed.status_code == 422
    assert malformed.json()["data"]["errors"][0]["code"] == "VALIDATION_ERROR"


def test_request_middleware_records_application_and_skips_health(
    app_context: tuple[TestClient, dict[str, str], dict[str, Any], dict[str, Any]],
) -> None:
    client, _headers, application, key = app_context
    asyncio.run(_clear_logs())
    app_id = str(application["id"])
    auth = {
        "Authorization": f"Bearer {key['key']}",
        "X-Request-ID": "req-middleware-log-1",
    }
    files = client.get(f"{settings.api_prefix}/files", headers=auth)
    assert files.status_code == 200, files.text
    for path in ["/", "/health", "/ready", "/docs", "/redoc", "/openapi.json"]:
        response = client.get(path)
        assert response.status_code in {200, 503}
    logs = asyncio.run(_fetch_logs())
    assert len(logs) == 1
    entry = logs[0]
    assert entry["path"] == f"{settings.api_prefix}/files"
    assert entry["application_id"] == app_id
    assert entry["method"] == "GET"
    assert entry["status_code"] == 200
    assert entry["request_id"] == "req-middleware-log-1"
    assert entry["latency_ms"] >= 0


def test_request_middleware_records_500_on_exception(
    admin_client: tuple[TestClient, dict[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, headers = admin_client
    asyncio.run(_clear_logs())

    async def boom(*args: Any, **kwargs: Any) -> dict[str, object]:
        raise RuntimeError("overview boom")

    monkeypatch.setattr("app.modules.overview.router.get_overview", boom)
    with pytest.raises(RuntimeError):
        client.get(f"{settings.api_prefix}/admin/overview", headers=headers)
    logs = asyncio.run(_fetch_logs(f"{settings.api_prefix}/admin/overview"))
    assert len(logs) == 1
    assert logs[0]["status_code"] == 500
