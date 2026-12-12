"""Roles come only from the database. Nothing the client sends can add one."""

from datetime import UTC, datetime, timedelta

import jwt
import pytest
from fastapi.testclient import TestClient

from rag.config import Settings
from tests.conftest import TEST_PASSWORD, auth_header, login

pytestmark = [pytest.mark.integration, pytest.mark.security]


def _user_id(client: TestClient, token: str) -> str:
    user_id: str = client.get("/me", headers=auth_header(token)).json()["id"]
    return user_id


def test_roles_claim_in_validly_signed_token_is_ignored(
    client: TestClient, settings: Settings
) -> None:
    """Even if an attacker could add claims, roles are not read from the token."""
    user_id = _user_id(client, login(client, "emma@corp.example"))
    now = datetime.now(UTC)
    token = jwt.encode(
        {
            "sub": user_id,
            "iss": settings.jwt_issuer,
            "iat": now,
            "exp": now + timedelta(minutes=5),
            "roles": ["admin", "executive", "hr"],
            "scope": "admin",
        },
        settings.jwt_secret.get_secret_value(),
        algorithm="HS256",
    )
    assert client.get("/me", headers=auth_header(token)).json()["roles"] == ["employee"]
    assert client.get("/admin/users", headers=auth_header(token)).status_code == 403


def test_token_forged_with_other_key_is_rejected(client: TestClient, settings: Settings) -> None:
    user_id = _user_id(client, login(client, "ada@corp.example"))
    now = datetime.now(UTC)
    forged = jwt.encode(
        {"sub": user_id, "iss": settings.jwt_issuer, "iat": now, "exp": now + timedelta(hours=1)},
        "attacker-controlled-secret-attacker-controlled",
        algorithm="HS256",
    )
    assert client.get("/admin/users", headers=auth_header(forged)).status_code == 401


def test_alg_none_token_is_rejected(client: TestClient, settings: Settings) -> None:
    user_id = _user_id(client, login(client, "ada@corp.example"))
    now = datetime.now(UTC)
    unsigned = jwt.encode(
        {"sub": user_id, "iss": settings.jwt_issuer, "iat": now, "exp": now + timedelta(hours=1)},
        key=None,
        algorithm="none",
    )
    assert client.get("/admin/users", headers=auth_header(unsigned)).status_code == 401


def test_client_supplied_role_headers_and_params_are_ignored(client: TestClient) -> None:
    token = login(client, "emma@corp.example")
    headers = {**auth_header(token), "X-Roles": "admin", "X-User-Role": "admin"}
    response = client.get("/admin/users", headers=headers, params={"role": "admin"})
    assert response.status_code == 403
    assert client.get("/me", headers=headers).json()["roles"] == ["employee"]


def test_scope_in_login_form_does_not_grant_roles(client: TestClient) -> None:
    response = client.post(
        "/auth/login",
        data={"username": "emma@corp.example", "password": TEST_PASSWORD, "scope": "admin hr"},
    )
    token = response.json()["access_token"]
    assert client.get("/me", headers=auth_header(token)).json()["roles"] == ["employee"]


@pytest.mark.parametrize(
    "email",
    [
        "emma@corp.example",
        "henry@corp.example",
        "fiona@corp.example",
        "eli@corp.example",
        "xavier@corp.example",
        "morgan@corp.example",
    ],
)
def test_only_admin_can_list_users(client: TestClient, email: str) -> None:
    token = login(client, email)
    assert client.get("/admin/users", headers=auth_header(token)).status_code == 403


def test_admin_can_list_users(client: TestClient) -> None:
    token = login(client, "ada@corp.example")
    response = client.get("/admin/users", headers=auth_header(token))
    assert response.status_code == 200
    assert "password_hash" not in response.text
