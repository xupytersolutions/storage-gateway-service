# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
from fastapi.testclient import TestClient

from app.core.config import settings


def _create_app(
    client: TestClient, admin_headers: dict[str, str], name: str = "Tenant A"
) -> dict[str, object]:
    r = client.post(
        f"{settings.api_prefix}/admin/applications",
        json={"name": name, "allow_public_files": False},
        headers=admin_headers,
    )
    assert r.status_code == 201
    body: dict[str, object] = r.json()
    data = body["data"]
    assert isinstance(data, dict)
    return {str(k): v for k, v in data.items()}


def _create_key(
    client: TestClient,
    admin_headers: dict[str, str],
    app_id: str,
    scopes: list[str],
    name: str = "k1",
) -> dict[str, object]:
    r = client.post(
        f"{settings.api_prefix}/admin/applications/{app_id}/keys",
        json={"name": name, "scopes": scopes},
        headers=admin_headers,
    )
    assert r.status_code == 201
    body: dict[str, object] = r.json()
    data = body["data"]
    assert isinstance(data, dict)
    return {str(k): v for k, v in data.items()}


def test_key_lifecycle_and_scope_enforcement(
    admin_client: tuple[TestClient, dict[str, str]],
) -> None:
    client, admin_headers = admin_client
    app = _create_app(client, admin_headers)
    app_id = str(app["id"])
    key = _create_key(client, admin_headers, app_id, ["files:read"])
    key_value = str(key["key"])
    assert key_value.startswith("sgk_")
    assert key["scopes"] == ["files:read"]

    # list masks plaintext
    listed = client.get(
        f"{settings.api_prefix}/admin/applications/{app_id}/keys", headers=admin_headers
    )
    assert listed.status_code == 200
    item = listed.json()["data"][0]
    assert "key" not in item
    assert item["key_prefix"] == key["key_prefix"]

    # missing/invalid key => 401
    noauth = client.get(f"{settings.api_prefix}/files")
    assert noauth.status_code == 401
    bad = client.get(
        f"{settings.api_prefix}/files", headers={"Authorization": "Bearer sgk_dead_beef"}
    )
    assert bad.status_code == 401
    assert bad.json()["data"]["errors"][0]["code"] == "API_KEY_INVALID"

    # missing scope => 403 (has read, needs write)
    denied = client.post(
        f"{settings.api_prefix}/files",
        headers={"Authorization": f"Bearer {key['key']}"},
        files={"file": ("hello.txt", b"hello", "text/plain")},
    )
    assert denied.status_code == 403
    assert denied.json()["data"]["errors"][0]["code"] == "API_KEY_SCOPE_DENIED"

    # rotate returns new plaintext and old key stops working
    rotated = client.post(
        f"{settings.api_prefix}/admin/applications/{app_id}/keys/{key['id']}/rotate",
        headers=admin_headers,
    )
    assert rotated.status_code == 200
    rotated_key = rotated.json()["data"]
    assert rotated_key["key"] != key["key"]
    old_use = client.get(
        f"{settings.api_prefix}/files", headers={"Authorization": f"Bearer {key['key']}"}
    )
    assert old_use.status_code == 401
    new_use = client.get(
        f"{settings.api_prefix}/files", headers={"Authorization": f"Bearer {rotated_key['key']}"}
    )
    # 200 empty list is fine; proves auth passed
    assert new_use.status_code == 200

    # revoke denies
    revoked = client.post(
        f"{settings.api_prefix}/admin/applications/{app_id}/keys/{key['id']}/revoke",
        headers=admin_headers,
    )
    assert revoked.status_code == 200
    assert revoked.json()["data"]["status"] == "revoked"
    after_revoke = client.get(
        f"{settings.api_prefix}/files", headers={"Authorization": f"Bearer {rotated_key['key']}"}
    )
    assert after_revoke.status_code == 401


def test_tenant_isolation_and_disabled_app(admin_client: tuple[TestClient, dict[str, str]]) -> None:
    client, admin_headers = admin_client
    app_a = _create_app(client, admin_headers, "A")
    app_b = _create_app(client, admin_headers, "B")
    app_a_id = str(app_a["id"])
    key_a = _create_key(
        client, admin_headers, app_a_id, ["files:read", "files:write", "files:delete"], name="ka"
    )
    key_b = _create_key(
        client,
        admin_headers,
        str(app_b["id"]),
        ["files:read", "files:write", "files:delete"],
        name="kb",
    )

    # need a provider for upload; create local filesystem provider via admin
    import tempfile

    tmp = tempfile.mkdtemp()
    prov = client.post(
        f"{settings.api_prefix}/admin/providers",
        json={
            "name": "local",
            "type": "filesystem",
            "enabled": True,
            "priority": 1,
            "config": {"base_path": tmp},
            "secrets": {},
        },
        headers=admin_headers,
    )
    assert prov.status_code == 201

    up = client.post(
        f"{settings.api_prefix}/files",
        headers={"Authorization": f"Bearer {key_a['key']}"},
        files={"file": ("a.txt", b"hello-a", "text/plain")},
    )
    assert up.status_code == 201
    file_id = up.json()["data"][0]["id"]

    # other tenant cannot see/delete
    get_other = client.get(
        f"{settings.api_prefix}/files/{file_id}",
        headers={"Authorization": f"Bearer {key_b['key']}"},
    )
    assert get_other.status_code == 404
    del_other = client.delete(
        f"{settings.api_prefix}/files/{file_id}",
        headers={"Authorization": f"Bearer {key_b['key']}"},
    )
    assert del_other.status_code == 404

    # disable app blocks key
    dis = client.patch(
        f"{settings.api_prefix}/admin/applications/{app_a_id}",
        json={"status": "disabled"},
        headers=admin_headers,
    )
    assert dis.status_code == 200
    denied = client.get(
        f"{settings.api_prefix}/files", headers={"Authorization": f"Bearer {key_a['key']}"}
    )
    assert denied.status_code == 403
    assert denied.json()["data"]["errors"][0]["code"] == "APPLICATION_DISABLED"
