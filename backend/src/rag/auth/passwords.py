"""Password hashing with Argon2 via pwdlib (the approach in the current FastAPI security docs)."""

from functools import lru_cache

from pwdlib import PasswordHash


@lru_cache
def _hasher() -> PasswordHash:
    return PasswordHash.recommended()


def hash_password(password: str) -> str:
    return _hasher().hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    return _hasher().verify(password, password_hash)


@lru_cache
def dummy_hash() -> str:
    """A real hash checked when the user does not exist, so timing does not reveal valid emails."""
    return hash_password("dummy-password-for-timing-equalisation")
