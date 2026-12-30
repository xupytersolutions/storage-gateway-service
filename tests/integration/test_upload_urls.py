# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false
import tempfile
from typing import cast

from fastapi.testclient import TestClient

from app.core.config import settings


def _create_app(client: TestClient, admin_headers: dict[str, str]) -> dict[str, object]:
    r = client.post(
        f"{settings.api_prefix}/admin/applications",
        json={"name": "Upload URL App", "allow_public_files": False},
        headers=admin_headers,
    )
    assert r.status_code == 201
    return cast(dict[str, object], r.json()["data"])


def _create_key(
    client: TestClient, admin_headers: dict[str, str], app_id: str, scopes: list[str]
) -> str:
    r = client.post(
        f"{settings.api_prefix}/admin/applications/{app_id}/keys",
        json={"name": "k", "scopes": scopes},
        headers=admin_headers,
    )
    assert r.status_code == 201
    return str(r.json()["data"]["key"])


def _create_provider(client: TestClient, admin_headers: dict[str, str]) -> None:
    tmp = tempfile.mkdtemp()
    r = client.post(
        f"{settings.api_prefix}/admin/providers",
        json={
            "name": f"local-{tmp[-6:]}",
            "type": "filesystem",
            "enabled": True,
            "priority": 1,
            "config": {"base_path": tmp},
            "secrets": {},
        },
        headers=admin_headers,
    )
    assert r.status_code == 201


def test_one_time_upload_url_happy_path(admin_client: tuple[TestClient, dict[str, str]]) -> None:
    client, admin_headers = admin_client
    app = _create_app(client, admin_headers)
    key = _create_key(client, admin_headers, str(app["id"]), ["files:read", "files:write"])
    _create_provider(client, admin_headers)

    created = client.post(
        f"{settings.api_prefix}/files/upload-urls",
        headers={"Authorization": f"Bearer {key}"},
        json={
            "filename": "hello.txt",
            "content_types": ["text/plain"],
            "max_size_bytes": 1024,
            "expires_in_seconds": 600,
            "visibility": "private",
            "on_duplicate": "reject",
        },
    )
    assert created.status_code == 201
    data = created.json()["data"]
    assert data["status"] == "pending"
    assert data["upload_url"].startswith(f"{settings.api_prefix}/uploads/")

    upload = client.put(
        data["upload_url"],
        content=b"hello world",
        headers={"Content-Type": "text/plain"},
    )
    assert upload.status_code == 201
    file_data = upload.json()["data"]
    assert file_data["filename"] == "hello.txt"
    assert file_data["size_bytes"] == 11

    # cannot reuse
    replay = client.put(
        data["upload_url"], content=b"hello world", headers={"Content-Type": "text/plain"}
    )
    assert replay.status_code == 429
    assert replay.json()["data"]["errors"][0]["code"] == "UPLOAD_URL_CONSUMED"

    listed = client.get(f"{settings.api_prefix}/files", headers={"Authorization": f"Bearer {key}"})
    assert listed.status_code == 200
    assert listed.json()["meta"]["total"] == 1


def test_upload_url_rejects_bad_content_type_and_size(
    admin_client: tuple[TestClient, dict[str, str]],
) -> None:
    client, admin_headers = admin_client
    app = _create_app(client, admin_headers)
    key = _create_key(client, admin_headers, str(app["id"]), ["files:write"])
    _create_provider(client, admin_headers)

    created = client.post(
        f"{settings.api_prefix}/files/upload-urls",
        headers={"Authorization": f"Bearer {key}"},
        json={"filename": "a.png", "content_types": ["image/png"], "max_size_bytes": 5},
    )
    assert created.status_code == 201
    url = created.json()["data"]["upload_url"]

    bad_type = client.put(url, content=b"abc", headers={"Content-Type": "text/plain"})
    assert bad_type.status_code == 415
    assert bad_type.json()["data"]["errors"][0]["code"] == "UPLOAD_CONTENT_TYPE_NOT_ALLOWED"

    too_large = client.put(url, content=b"123456", headers={"Content-Type": "image/png"})
    assert too_large.status_code == 413

    # still usable after failed attempt (lease released)
    ok = client.put(url, content=b"12345", headers={"Content-Type": "image/png"})
    assert ok.status_code == 201


def test_upload_url_requires_write_scope(admin_client: tuple[TestClient, dict[str, str]]) -> None:
    client, admin_headers = admin_client
    app = _create_app(client, admin_headers)
    key = _create_key(client, admin_headers, str(app["id"]), ["files:read"])
    r = client.post(
        f"{settings.api_prefix}/files/upload-urls",
        headers={"Authorization": f"Bearer {key}"},
        json={"filename": "a.txt", "content_types": ["text/plain"], "max_size_bytes": 10},
    )
    assert r.status_code == 403
