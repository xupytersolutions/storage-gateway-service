# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
from fastapi.testclient import TestClient


def test_bootstrap_login_session_logout(client: TestClient) -> None:
    r = client.post(
        "/api/v1/admin/bootstrap",
        json={"email": "admin@example.com", "password": "a-strong-password-12plus"},
    )
    assert r.status_code == 201
    body = r.json()
    assert body["data"]["email"] == "admin@example.com"
    assert body["meta"]["requestId"]

    # second bootstrap blocked
    r2 = client.post(
        "/api/v1/admin/bootstrap",
        json={"email": "b@example.com", "password": "a-strong-password-12plus"},
    )
    assert r2.status_code == 409
    assert r2.json()["data"]["errors"][0]["code"] == "ADMIN_EXISTS"

    # login sets cookies
    login = client.post(
        "/api/v1/admin/login",
        json={"email": "admin@example.com", "password": "a-strong-password-12plus"},
    )
    assert login.status_code == 200
    assert client.cookies.get("sg_admin_session")
    csrf = client.cookies.get("sg_admin_csrf")
    assert csrf

    session = client.get("/api/v1/admin/session")
    assert session.status_code == 200
    assert session.json()["data"]["email"] == "admin@example.com"

    # logout requires csrf
    bad_logout = client.post("/api/v1/admin/logout")
    assert bad_logout.status_code == 403
    assert bad_logout.json()["data"]["errors"][0]["code"] == "CSRF_INVALID"

    ok_logout = client.post("/api/v1/admin/logout", headers={"X-CSRF-Token": csrf})
    assert ok_logout.status_code == 200

    # session gone
    session2 = client.get("/api/v1/admin/session")
    assert session2.status_code == 401


def test_login_invalid_credentials(client: TestClient) -> None:
    client.post(
        "/api/v1/admin/bootstrap",
        json={"email": "admin@example.com", "password": "a-strong-password-12plus"},
    )
    bad = client.post(
        "/api/v1/admin/login", json={"email": "admin@example.com", "password": "wrong-password-123"}
    )
    assert bad.status_code == 401
    assert bad.json()["data"]["errors"][0]["code"] == "INVALID_CREDENTIALS"
