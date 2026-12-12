import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest

from rag.auth.tokens import InvalidTokenError, create_access_token, decode_access_token
from rag.config import Settings


def test_round_trip_returns_user_id(settings: Settings) -> None:
    user_id = uuid.uuid4()
    assert decode_access_token(create_access_token(user_id, settings), settings) == user_id


def test_token_contains_no_roles(settings: Settings) -> None:
    token = create_access_token(uuid.uuid4(), settings)
    claims = jwt.decode(token, options={"verify_signature": False})
    assert set(claims) == {"sub", "iss", "iat", "exp"}


def test_expired_token_rejected(settings: Settings) -> None:
    past = datetime.now(UTC) - timedelta(minutes=settings.jwt_access_token_minutes + 1)
    token = create_access_token(uuid.uuid4(), settings, now=past)
    with pytest.raises(InvalidTokenError):
        decode_access_token(token, settings)


def test_wrong_secret_rejected(settings: Settings) -> None:
    forged = jwt.encode(
        {"sub": str(uuid.uuid4()), "iss": settings.jwt_issuer, "iat": 0, "exp": 2**31},
        "another-secret-that-is-long-enough-to-be-valid",
        algorithm="HS256",
    )
    with pytest.raises(InvalidTokenError):
        decode_access_token(forged, settings)


def test_alg_none_rejected(settings: Settings) -> None:
    unsigned = jwt.encode(
        {"sub": str(uuid.uuid4()), "iss": settings.jwt_issuer, "iat": 0, "exp": 2**31},
        key=None,
        algorithm="none",
    )
    with pytest.raises(InvalidTokenError):
        decode_access_token(unsigned, settings)


def test_wrong_issuer_rejected(settings: Settings) -> None:
    token = jwt.encode(
        {"sub": str(uuid.uuid4()), "iss": "someone-else", "iat": 0, "exp": 2**31},
        settings.jwt_secret.get_secret_value(),
        algorithm="HS256",
    )
    with pytest.raises(InvalidTokenError):
        decode_access_token(token, settings)


@pytest.mark.parametrize("missing", ["sub", "exp", "iat", "iss"])
def test_missing_claim_rejected(settings: Settings, missing: str) -> None:
    claims: dict[str, object] = {
        "sub": str(uuid.uuid4()),
        "iss": settings.jwt_issuer,
        "iat": 0,
        "exp": 2**31,
    }
    del claims[missing]
    token = jwt.encode(claims, settings.jwt_secret.get_secret_value(), algorithm="HS256")
    with pytest.raises(InvalidTokenError):
        decode_access_token(token, settings)


def test_non_uuid_subject_rejected(settings: Settings) -> None:
    token = jwt.encode(
        {"sub": "admin", "iss": settings.jwt_issuer, "iat": 0, "exp": 2**31},
        settings.jwt_secret.get_secret_value(),
        algorithm="HS256",
    )
    with pytest.raises(InvalidTokenError):
        decode_access_token(token, settings)


def test_garbage_rejected(settings: Settings) -> None:
    with pytest.raises(InvalidTokenError):
        decode_access_token("not.a.token", settings)
