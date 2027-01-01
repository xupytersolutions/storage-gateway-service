from typing import cast

from app.core.logging import redact, sanitize_message


def test_redact_hides_sensitive_keys_and_values() -> None:
    payload = {
        "password": "p@ss",
        "nested": {"api_key": "secret", "safe": "ok"},
        "authorization": "Bearer abc.def",
        "items": ["token=xyz", "plain"],
    }
    result = cast(dict[str, object], redact(payload))
    assert result["password"] == "[REDACTED]"
    assert result["authorization"] == "[REDACTED]"
    nested = cast(dict[str, object], result["nested"])
    assert nested["api_key"] == "[REDACTED]"
    assert nested["safe"] == "ok"


def test_sanitize_message_masks_tokens_and_secrets() -> None:
    message = "call failed authorization=Bearer secret-token password=hunter2 ok=true"
    sanitized = sanitize_message(message)
    assert "secret-token" not in sanitized
    assert "hunter2" not in sanitized
    assert "ok=true" in sanitized
