# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false
import tempfile
from typing import Any, cast

from fastapi.testclient import TestClient

from app.core.config import settings


def _create_app(
    client: TestClient, admin_headers: dict[str, str], *, allow_public: bool = False
) -> dict[str, object]:
    r = client.post(
        f"{settings.api_prefix}/admin/applications",
        json={"name": "Files App", "allow_public_files": allow_public},
        headers=admin_headers,
    )
    assert r.status_code == 201
    body = cast(dict[str, Any], r.json())
    return cast(dict[str, object], body["data"])


def _create_key(
    client: TestClient, admin_headers: dict[str, str], app_id: str, scopes: list[str]
) -> str:
    r = client.post(
        f"{settings.api_prefix}/admin/applications/{app_id}/keys",
        json={"name": "k", "scopes": scopes},
        headers=admin_headers,
    )
    assert r.status_code == 201
    body = cast(dict[str, Any], r.json())
    return str(body["data"]["key"])


def _create_provider(client: TestClient, admin_headers: dict[str, str]) -> str:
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
    return tmp


def test_upload_list_get_download_delete_and_range(
    admin_client: tuple[TestClient, dict[str, str]],
) -> None:
    client, admin_headers = admin_client
    app = _create_app(client, admin_headers)
    key = _create_key(
        client, admin_headers, str(app["id"]), ["files:read", "files:write", "files:delete"]
    )
    _create_provider(client, admin_headers)

    up = client.post(
        f"{settings.api_prefix}/files",
        headers={"Authorization": f"Bearer {key}"},
        files={"file": ("hello.txt", b"hello world", "text/plain")},
    )
    assert up.status_code == 201
    item = up.json()["data"][0]
    file_id = item["id"]
    assert item["visibility"] == "private"
    assert item["deduped"] is False

    listed = client.get(f"{settings.api_prefix}/files", headers={"Authorization": f"Bearer {key}"})
    assert listed.status_code == 200
    assert listed.json()["meta"]["total"] == 1

    got = client.get(
        f"{settings.api_prefix}/files/{file_id}", headers={"Authorization": f"Bearer {key}"}
    )
    assert got.status_code == 200
    assert got.headers["Cache-Control"] == "no-store"

    dl = client.get(
        f"{settings.api_prefix}/files/{file_id}/download",
        headers={"Authorization": f"Bearer {key}"},
    )
    assert dl.status_code == 200
    assert dl.content == b"hello world"
    assert dl.headers["Accept-Ranges"] == "bytes"
    etag = dl.headers["ETag"]

    rng = client.get(
        f"{settings.api_prefix}/files/{file_id}/download",
        headers={"Authorization": f"Bearer {key}", "Range": "bytes=0-4"},
    )
    assert rng.status_code == 206
    assert rng.content == b"hello"
    assert rng.headers["Content-Range"].startswith("bytes 0-4/")

    not_mod = client.get(
        f"{settings.api_prefix}/files/{file_id}/download",
        headers={"Authorization": f"Bearer {key}", "If-None-Match": etag},
    )
    assert not_mod.status_code == 304

    no_auth = client.get(f"{settings.api_prefix}/files/{file_id}/download")
    assert no_auth.status_code == 401

    dele = client.delete(
        f"{settings.api_prefix}/files/{file_id}", headers={"Authorization": f"Bearer {key}"}
    )
    assert dele.status_code == 204

    missing = client.get(
        f"{settings.api_prefix}/files/{file_id}", headers={"Authorization": f"Bearer {key}"}
    )
    assert missing.status_code == 404


def test_dedupe_modes_and_tenant_isolation(admin_client: tuple[TestClient, dict[str, str]]) -> None:
    client, admin_headers = admin_client
    app1 = _create_app(client, admin_headers)
    app2 = _create_app(client, admin_headers)
    key1 = _create_key(
        client, admin_headers, str(app1["id"]), ["files:read", "files:write", "files:delete"]
    )
    key2 = _create_key(
        client, admin_headers, str(app2["id"]), ["files:read", "files:write", "files:delete"]
    )
    _create_provider(client, admin_headers)

    first = client.post(
        f"{settings.api_prefix}/files",
        headers={"Authorization": f"Bearer {key1}"},
        files={"file": ("a.txt", b"same", "text/plain")},
        data={"on_duplicate": "allow"},
    )
    assert first.status_code == 201
    first_id = first.json()["data"][0]["id"]

    reused = client.post(
        f"{settings.api_prefix}/files",
        headers={"Authorization": f"Bearer {key1}"},
        files={"file": ("b.txt", b"same", "text/plain")},
        data={"on_duplicate": "reuse"},
    )
    assert reused.status_code == 201
    assert reused.json()["data"][0]["id"] == first_id
    assert reused.json()["data"][0]["deduped"] is True

    rejected = client.post(
        f"{settings.api_prefix}/files",
        headers={"Authorization": f"Bearer {key1}"},
        files={"file": ("c.txt", b"same", "text/plain")},
        data={"on_duplicate": "reject"},
    )
    assert rejected.status_code == 409
    assert rejected.json()["data"]["errors"][0]["code"] == "FILE_DUPLICATE"

    other = client.post(
        f"{settings.api_prefix}/files",
        headers={"Authorization": f"Bearer {key2}"},
        files={"file": ("d.txt", b"same", "text/plain")},
        data={"on_duplicate": "reuse"},
    )
    assert other.status_code == 201
    assert other.json()["data"][0]["id"] != first_id

    cross = client.get(
        f"{settings.api_prefix}/files/{first_id}", headers={"Authorization": f"Bearer {key2}"}
    )
    assert cross.status_code == 404


def test_public_file_download_and_policy(admin_client: tuple[TestClient, dict[str, str]]) -> None:
    client, admin_headers = admin_client
    app = _create_app(client, admin_headers, allow_public=True)
    key = _create_key(
        client, admin_headers, str(app["id"]), ["files:read", "files:write", "files:delete"]
    )
    _create_provider(client, admin_headers)

    up = client.post(
        f"{settings.api_prefix}/files",
        headers={"Authorization": f"Bearer {key}"},
        files={"file": ("pub.txt", b"public-bytes", "text/plain")},
        data={"visibility": "public"},
    )
    assert up.status_code == 201
    item = up.json()["data"][0]
    file_id = item["id"]
    assert item["visibility"] == "public"
    assert item["url"] is not None

    anon = client.get(f"{settings.api_prefix}/files/{file_id}/download")
    assert anon.status_code == 200
    assert anon.content == b"public-bytes"
    assert "public" in anon.headers["Cache-Control"]

    # policy gate
    app2 = _create_app(client, admin_headers, allow_public=False)
    key2 = _create_key(
        client, admin_headers, str(app2["id"]), ["files:read", "files:write", "files:delete"]
    )
    denied = client.post(
        f"{settings.api_prefix}/files",
        headers={"Authorization": f"Bearer {key2}"},
        files={"file": ("x.txt", b"x", "text/plain")},
        data={"visibility": "public"},
    )
    assert denied.status_code == 403
    assert denied.json()["data"]["errors"][0]["code"] == "PUBLIC_FILES_DISABLED"
