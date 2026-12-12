import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from rag.auth.roles import Role
from rag.cli.seed import DEMO_USERS, DemoUser
from rag.db.models import User, UserRole
from tests.conftest import TEST_PASSWORD, auth_header, login

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("demo", DEMO_USERS, ids=lambda d: d.email.split("@")[0])
def test_each_demo_user_logs_in_and_sees_db_roles(client: TestClient, demo: DemoUser) -> None:
    token = login(client, demo.email)
    body = client.get("/me", headers=auth_header(token)).json()
    assert body["email"] == demo.email
    assert body["roles"] == sorted(demo.roles)


def test_login_is_case_insensitive_on_email(client: TestClient) -> None:
    login(client, "EMMA@Corp.Example")


def test_wrong_password_and_unknown_email_look_identical(client: TestClient) -> None:
    wrong = client.post(
        "/auth/login", data={"username": "emma@corp.example", "password": "nope-nope"}
    )
    unknown = client.post(
        "/auth/login", data={"username": "nobody@corp.example", "password": TEST_PASSWORD}
    )
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()


def test_me_requires_token(client: TestClient) -> None:
    assert client.get("/me").status_code == 401


def test_deactivated_user_cannot_log_in_and_old_token_stops_working(
    client: TestClient, db_session: Session
) -> None:
    token = login(client, "henry@corp.example")
    user = db_session.scalars(select(User).where(User.email == "henry@corp.example")).one()
    user.is_active = False
    db_session.commit()

    assert client.get("/me", headers=auth_header(token)).status_code == 401
    response = client.post(
        "/auth/login", data={"username": "henry@corp.example", "password": TEST_PASSWORD}
    )
    assert response.status_code == 401


def test_role_revocation_takes_effect_without_new_token(
    client: TestClient, db_session: Session
) -> None:
    token = login(client, "henry@corp.example")
    assert "hr" in client.get("/me", headers=auth_header(token)).json()["roles"]

    user = db_session.scalars(select(User).where(User.email == "henry@corp.example")).one()
    db_session.execute(
        delete(UserRole).where(UserRole.user_id == user.id, UserRole.role == Role.HR)
    )
    db_session.commit()

    assert client.get("/me", headers=auth_header(token)).json()["roles"] == ["employee"]


def test_ready_reports_postgres(client: TestClient) -> None:
    response = client.get("/ready")
    assert response.status_code == 200
    assert response.json()["checks"]["postgres"] == "ok"


def test_responses_carry_request_id(client: TestClient) -> None:
    assert client.get("/health").headers["X-Request-ID"]
