import pytest
from pydantic import ValidationError

from rag.auth.passwords import hash_password, verify_password
from rag.config import Settings


def test_hash_verifies_and_is_salted() -> None:
    first, second = hash_password("s3cret-pass"), hash_password("s3cret-pass")
    assert first != second
    assert first.startswith("$argon2")
    assert verify_password("s3cret-pass", first)
    assert not verify_password("wrong-pass", first)


def test_short_jwt_secret_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(jwt_secret="too-short", _env_file=None)
