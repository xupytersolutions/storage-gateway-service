from app.core.security import (
    api_key_prefix,
    generate_api_key,
    hash_password,
    hash_token,
    new_token,
    secrets_match,
    verify_password,
)


def test_password_hash_and_verify() -> None:
    stored = hash_password("a-strong-password-12plus")
    assert stored != "a-strong-password-12plus"
    assert verify_password("a-strong-password-12plus", stored)
    assert not verify_password("wrong-password", stored)
    assert not verify_password("wrong-password", "broken")


def test_api_key_generation_and_prefix() -> None:
    generated = generate_api_key()
    assert generated.plaintext.startswith(generated.prefix + "_")
    assert len(generated.key_hash) == 64
    assert api_key_prefix(generated.plaintext) == generated.prefix
    assert api_key_prefix("bad") is None


def test_token_helpers() -> None:
    token = new_token(16)
    assert token
    assert hash_token(token) == hash_token(token)
    assert hash_token(token) != hash_token(token + "x")
    assert secrets_match("abc", "abc")
    assert not secrets_match("abc", "abd")
