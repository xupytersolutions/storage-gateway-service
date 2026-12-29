import pytest

from app.core.errors import AppError
from app.modules.applications.service import _normalize_scopes, _slugify  # pyright: ignore[reportPrivateUsage]


def test_slugify_normalizes() -> None:
    assert _slugify("My App 123!!") == "my-app-123"
    assert _slugify("___").startswith("app-")


def test_normalize_scopes_validates() -> None:
    assert _normalize_scopes(["files:write", "files:read", "files:read"]) == [
        "files:read",
        "files:write",
    ]
    with pytest.raises(AppError) as err:
        _normalize_scopes(["files:read", "nope"])
    assert err.value.code == "VALIDATION_ERROR"
    with pytest.raises(AppError):
        _normalize_scopes([])
