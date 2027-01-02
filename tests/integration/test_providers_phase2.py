# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false
import tempfile
from typing import Any, cast

from fastapi.testclient import TestClient

from app.core.config import settings


def _create_app(client: TestClient, admin_headers: dict[str, str]) -> dict[str, object]:
    r = client.post(
        f"{settings.api_prefix}/admin/applications",
        json={"name": "P2", "allow_public_files": False},
        headers=admin_headers,
    )
    assert r.status_code == 201
    body = cast(dict[str, Any], r.json())
    return cast(dict[str, object], body["data"])


def _create_key(client: TestClient, admin_headers: dict[str, str], app_id: str) -> str:
    r = client.post(
        f"{settings.api_prefix}/admin/applications/{app_id}/keys",
        json={"name": "k", "scopes": ["files:read", "files:write", "files:delete"]},
        headers=admin_headers,
    )
    assert r.status_code == 201
    body = cast(dict[str, Any], r.json())
    return str(body["data"]["key"])


def _create_provider(
    client: TestClient,
    admin_headers: dict[str, str],
    *,
    name: str,
    priority: int,
    base_path: str,
    max_file_size_bytes: int | None = None,
    max_total_bytes: int | None = None,
    enabled: bool = True,
) -> dict[str, object]:
    r = client.post(
        f"{settings.api_prefix}/admin/providers",
        json={
            "name": name,
            "type": "filesystem",
            "enabled": enabled,
            "priority": priority,
            "config": {"base_path": base_path},
            "secrets": {},
            "max_file_size_bytes": max_file_size_bytes,
            "max_total_bytes": max_total_bytes,
        },
        headers=admin_headers,
    )
    assert r.status_code == 201
    body = cast(dict[str, Any], r.json())
    return cast(dict[str, object], body["data"])


def test_provider_health_check_and_crud(admin_client: tuple[TestClient, dict[str, str]]) -> None:
    client, admin_headers = admin_client
    tmp = tempfile.mkdtemp()
    provider = _create_provider(client, admin_headers, name="local", priority=1, base_path=tmp)
    pid = str(provider["id"])

    got = client.get(f"{settings.api_prefix}/admin/providers/{pid}", headers=admin_headers)
    assert got.status_code == 200
    assert got.json()["data"]["name"] == "local"

    hc = client.post(
        f"{settings.api_prefix}/admin/providers/{pid}/health-check", headers=admin_headers
    )
    assert hc.status_code == 200
    data = hc.json()["data"]
    assert data["health_status"] == "healthy"
    assert data["last_health_at"] is not None

    upd = client.patch(
        f"{settings.api_prefix}/admin/providers/{pid}",
        json={"enabled": False, "priority": 5},
        headers=admin_headers,
    )
    assert upd.status_code == 200
    assert upd.json()["data"]["enabled"] is False
    assert upd.json()["data"]["priority"] == 5


def test_upload_auto_switch_on_provider_failure(
    admin_client: tuple[TestClient, dict[str, str]],
) -> None:
    client, admin_headers = admin_client
    app = _create_app(client, admin_headers)
    key = _create_key(client, admin_headers, str(app["id"]))

    bad = _create_provider(
        client, admin_headers, name="bad", priority=1, base_path="/proc/does-not-work/storage-gw"
    )
    good_dir = tempfile.mkdtemp()
    good = _create_provider(client, admin_headers, name="good", priority=2, base_path=good_dir)

    up = client.post(
        f"{settings.api_prefix}/files",
        headers={"Authorization": f"Bearer {key}"},
        files={"file": ("hello.txt", b"hello", "text/plain")},
        data={"auto_switch": "true"},
    )
    assert up.status_code == 201
    item = up.json()["data"][0]
    assert item["provider"] == "good"
    assert item["deduped"] is False

    # bad provider marked unhealthy
    got_bad = client.get(
        f"{settings.api_prefix}/admin/providers/{bad['id']}", headers=admin_headers
    )
    assert got_bad.json()["data"]["health_status"] == "unhealthy"
    got_good = client.get(
        f"{settings.api_prefix}/admin/providers/{good['id']}", headers=admin_headers
    )
    assert got_good.json()["data"]["health_status"] == "healthy"


def test_upload_no_auto_switch_returns_503(admin_client: tuple[TestClient, dict[str, str]]) -> None:
    client, admin_headers = admin_client
    app = _create_app(client, admin_headers)
    key = _create_key(client, admin_headers, str(app["id"]))
    _create_provider(client, admin_headers, name="bad", priority=1, base_path="/proc/nope/x")

    up = client.post(
        f"{settings.api_prefix}/files",
        headers={"Authorization": f"Bearer {key}"},
        files={"file": ("hello.txt", b"hello", "text/plain")},
        data={"auto_switch": "false"},
    )
    assert up.status_code == 503
    error = up.json()["data"]["errors"][0]
    assert error["code"] == "PROVIDER_UNAVAILABLE"
    assert "/proc/nope" not in str(error)


def test_quota_and_file_too_large(admin_client: tuple[TestClient, dict[str, str]]) -> None:
    client, admin_headers = admin_client
    app = _create_app(client, admin_headers)
    key = _create_key(client, admin_headers, str(app["id"]))
    tmp = tempfile.mkdtemp()
    _create_provider(
        client,
        admin_headers,
        name="limited",
        priority=1,
        base_path=tmp,
        max_file_size_bytes=10,
        max_total_bytes=5,
    )

    too_big = client.post(
        f"{settings.api_prefix}/files",
        headers={"Authorization": f"Bearer {key}"},
        files={"file": ("big.txt", b"01234567890", "text/plain")},
    )
    assert too_big.status_code == 413
    assert too_big.json()["data"]["errors"][0]["code"] == "FILE_TOO_LARGE"

    ok = client.post(
        f"{settings.api_prefix}/files",
        headers={"Authorization": f"Bearer {key}"},
        files={"file": ("ok.txt", b"12345", "text/plain")},
    )
    assert ok.status_code == 201

    quota = client.post(
        f"{settings.api_prefix}/files",
        headers={"Authorization": f"Bearer {key}"},
        files={"file": ("next.txt", b"1", "text/plain")},
    )
    assert quota.status_code == 507
    assert quota.json()["data"]["errors"][0]["code"] == "PROVIDER_QUOTA_EXCEEDED"
