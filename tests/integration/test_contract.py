from fastapi.testclient import TestClient

from app.config import settings


def test_health_ready_and_meta_headers(client: TestClient) -> None:
    root = client.get("/")
    assert root.status_code == 200
    assert root.json()["status"] == "ok"
    assert root.json()["apiPrefix"] == settings.api_prefix

    health = client.get("/health", headers={"X-Request-ID": "req-health-1"})
    assert health.status_code == 200
    assert health.headers["X-Request-ID"] == "req-health-1"
    assert health.headers["X-Correlation-ID"] == "req-health-1"
    body = health.json()
    assert body["data"]["status"] == "ok"
    assert body["meta"]["requestId"] == "req-health-1"
    assert body["meta"]["correlationId"] == "req-health-1"

    ready = client.get("/ready")
    assert ready.status_code in {200, 503}
    assert "checks" in ready.json()["data"]
    assert ready.json()["meta"]["correlationId"]


def test_error_envelope_correlation_and_security_headers(client: TestClient) -> None:
    response = client.get(
        f"{settings.api_prefix}/files",
        headers={"X-Request-ID": "req-err-1", "X-Correlation-ID": "corr-err-1"},
    )
    assert response.status_code == 401
    assert response.headers["X-Request-ID"] == "req-err-1"
    assert response.headers["X-Correlation-ID"] == "corr-err-1"
    assert response.headers["x-content-type-options"].lower() == "nosniff"
    assert "x-frame-options" in response.headers
    body = response.json()
    assert body["data"]["errors"][0]["code"] == "UNAUTHORIZED"
    assert body["meta"] == {"requestId": "req-err-1", "correlationId": "corr-err-1"}


def test_csrf_rejects_untrusted_origin(
    admin_client: tuple[TestClient, dict[str, str]],
) -> None:
    client, headers = admin_client
    response = client.patch(
        f"{settings.api_prefix}/admin/applications/missing",
        json={"name": "nope"},
        headers={**headers, "Origin": "https://evil.example"},
    )
    assert response.status_code == 403
    assert response.json()["data"]["errors"][0]["code"] == "CSRF_INVALID"


def test_list_contract_pagination_filter_and_sort(
    admin_client: tuple[TestClient, dict[str, str]],
) -> None:
    client, headers = admin_client
    for name in ("Gamma", "Alpha", "Beta"):
        created = client.post(
            f"{settings.api_prefix}/admin/applications",
            json={"name": name, "allow_public_files": False},
            headers=headers,
        )
        assert created.status_code == 201

    first = client.get(
        f"{settings.api_prefix}/admin/applications",
        params={"page": 1, "size": 2, "filter": "status:active", "sort": "name"},
        headers=headers,
    )
    assert first.status_code == 200
    body = first.json()
    assert body["meta"]["total"] == 3
    assert body["meta"]["skip"] == 0
    assert body["meta"]["limit"] == 2
    assert [item["name"] for item in body["data"]] == ["Alpha", "Beta"]

    second = client.get(
        f"{settings.api_prefix}/admin/applications",
        params={"page": 2, "size": 2, "filter": "status:active", "sort": "-name"},
        headers=headers,
    )
    assert second.status_code == 200
    assert [item["name"] for item in second.json()["data"]] == ["Alpha"]

    searched = client.get(
        f"{settings.api_prefix}/admin/applications",
        params={"search": "amm", "sort": "name"},
        headers=headers,
    )
    assert searched.status_code == 200
    assert [item["name"] for item in searched.json()["data"]] == ["Gamma"]
