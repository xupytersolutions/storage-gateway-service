# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false
import io
import tempfile
import zipfile
from typing import Any, cast

from fastapi.testclient import TestClient

from app.core.config import settings


def _app(client: TestClient, h: dict[str, str]) -> str:
    r = client.post(
        f"{settings.api_prefix}/admin/applications",
        json={"name": "Scratch App", "allow_public_files": False},
        headers=h,
    )
    assert r.status_code == 201, r.text
    return str(cast(dict[str, Any], r.json()["data"])["id"])


def _key(client: TestClient, h: dict[str, str], app_id: str) -> str:
    r = client.post(
        f"{settings.api_prefix}/admin/applications/{app_id}/keys",
        json={"name": "k", "scopes": ["files:read", "files:write", "files:delete"]},
        headers=h,
    )
    assert r.status_code == 201, r.text
    return str(cast(dict[str, Any], r.json()["data"])["key"])


def _provider(client: TestClient, h: dict[str, str]) -> None:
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
        headers=h,
    )
    assert r.status_code == 201, r.text


def _zip_bytes(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_refactored_upload_and_overview_paths(
    admin_client: tuple[TestClient, dict[str, str]],
) -> None:
    client, h = admin_client
    app_id = _app(client, h)
    key = _key(client, h, app_id)
    _provider(client, h)
    auth = {"Authorization": f"Bearer {key}"}

    zbytes = _zip_bytes({"dir/one.txt": b"ONE", "two.txt": b"TWO2"})
    each = client.post(
        f"{settings.api_prefix}/files",
        headers=auth,
        files={"file": ("entries.zip", zbytes, "application/zip")},
        data={"archive_format": "zip", "bundle_mode": "each"},
    )
    assert each.status_code == 201, each.text
    each_items = each.json()["data"]
    assert len(each_items) == 2, each.json()
    each_ids = [it["id"] for it in each_items]
    names = sorted(it["filename"] for it in each_items)
    assert names == ["one.txt", "two.txt"], names

    ordered_items = sorted(each_items, key=lambda x: x["filename"])
    for it, expected in zip(ordered_items, [b"ONE", b"TWO2"], strict=True):
        d = client.get(f"{settings.api_prefix}/files/{it['id']}/download", headers=auth)
        assert d.status_code == 200, d.text
        assert d.content == expected

    arch = client.post(
        f"{settings.api_prefix}/files",
        headers=auth,
        files=[
            ("file", ("a.txt", b"AAA", "text/plain")),
            ("file", ("b.txt", b"BBBB", "text/plain")),
        ],
        data={"archive_format": "zip", "bundle_mode": "archive"},
    )
    assert arch.status_code == 201, arch.text
    arch_items = arch.json()["data"]
    assert len(arch_items) == 1
    arch_id = arch_items[0]["id"]
    assert arch_items[0]["filename"].endswith(".zip")
    ad = client.get(f"{settings.api_prefix}/files/{arch_id}/download", headers=auth)
    assert ad.status_code == 200, ad.text
    with zipfile.ZipFile(io.BytesIO(ad.content)) as zf:
        assert sorted(zf.namelist()) == ["a.txt", "b.txt"]
        assert zf.read("a.txt") == b"AAA"
        assert zf.read("b.txt") == b"BBBB"

    bundle = client.post(
        f"{settings.api_prefix}/files/download-bundle",
        headers=auth,
        json={"file_ids": each_ids, "filename": "out.zip"},
    )
    assert bundle.status_code == 200, bundle.text
    assert bundle.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(bundle.content)) as zf:
        assert sorted(zf.namelist()) == ["one.txt", "two.txt"]
        assert zf.read("one.txt") == b"ONE"
        assert zf.read("two.txt") == b"TWO2"

    gz = client.post(
        f"{settings.api_prefix}/files",
        headers=auth,
        files={"file": ("g.txt", b"compress-me-please" * 20, "text/plain")},
        data={"compression": "gzip"},
    )
    assert gz.status_code == 201, gz.text
    gz_id = gz.json()["data"][0]["id"]
    gd = client.get(f"{settings.api_prefix}/files/{gz_id}/download", headers=auth)
    assert gd.status_code == 200, gd.text
    assert gd.content == b"compress-me-please" * 20

    ov = client.get(f"{settings.api_prefix}/admin/overview", headers=h)
    assert ov.status_code == 200, ov.text
    body = ov.json()
    assert set(body["data"].keys()) == {
        "service",
        "period",
        "totals",
        "by_provider",
        "by_application",
        "by_provider_total",
        "by_application_total",
    }
    assert body["data"]["service"] == "storage-gateway-service"
    assert set(body["data"]["period"].keys()) == {"from", "to"}
    assert {"requests", "server_errors", "rate_limited", "error_rate"} <= set(
        body["data"]["totals"].keys()
    )
    assert {"avg_latency_ms", "p95_latency_ms"} <= set(body["data"]["totals"].keys())
    assert body["data"]["totals"]["files"] >= 4
    assert body["meta"]["total"] == body["data"]["by_application_total"]
    assert body["data"]["by_provider_total"] >= 1
    prov = body["data"]["by_provider"][0]
    assert {"id", "name", "used_bytes", "remaining_bytes", "files_count"} <= set(prov.keys())
