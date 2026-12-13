"""Shared fixtures.

Unit tests need nothing running. Tests marked `integration` or `security` need PostgreSQL at
TEST_DATABASE_URL (default: the compose database on localhost). They fail loudly, not skip, when it
is unreachable, so a green run always means they actually ran.
"""

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from dotenv import dotenv_values

BACKEND_DIR = Path(__file__).resolve().parents[1]
TEST_JWT_SECRET = "test-secret-" + "x" * 40
TEST_PASSWORD = "test-password-123"

_dotenv = dotenv_values(BACKEND_DIR.parent / ".env")
_test_db_url = (
    os.environ.get("TEST_DATABASE_URL")
    or _dotenv.get("TEST_DATABASE_URL")
    or "postgresql+psycopg://rag:rag@127.0.0.1:5432/rag_test"
)

# Must be set before rag.config is imported anywhere. Env vars override the .env file.
os.environ["JWT_SECRET"] = TEST_JWT_SECRET
os.environ["DEMO_USER_PASSWORD"] = TEST_PASSWORD
os.environ["LOG_JSON"] = "false"
os.environ["LOG_LEVEL"] = "WARNING"
os.environ["DATABASE_URL"] = _test_db_url
os.environ.setdefault("QDRANT_URL", str(_dotenv.get("QDRANT_URL") or "http://127.0.0.1:6333"))
# Parallel test runs can isolate themselves with their own TEST_DATABASE_URL and
# TEST_QDRANT_COLLECTION.
os.environ["QDRANT_COLLECTION"] = os.environ.get("TEST_QDRANT_COLLECTION", "test_chunks")
os.environ["EMBEDDING_PROVIDER"] = "fake"
os.environ["EMBEDDING_DIM"] = "64"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from rag.config import Settings, get_settings  # noqa: E402


@pytest.fixture
def settings() -> Settings:
    return get_settings()


def _ensure_database(url: str) -> None:
    target = make_url(url)
    admin_engine = create_engine(
        target.set(database="postgres"), isolation_level="AUTOCOMMIT", pool_pre_ping=True
    )
    try:
        with admin_engine.connect() as conn:
            exists = conn.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = :name"),
                {"name": target.database},
            )
            if not exists:
                conn.execute(text(f'CREATE DATABASE "{target.database}"'))
    finally:
        admin_engine.dispose()


def _alembic(command_name: str, revision: str) -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", os.environ["DATABASE_URL"])
    getattr(command, command_name)(cfg, revision)


@pytest.fixture(scope="session")
def migrated_db() -> str:
    url = os.environ["DATABASE_URL"]
    try:
        _ensure_database(url)
    except Exception as exc:  # pragma: no cover - environment problem, reported clearly
        pytest.fail(
            f"PostgreSQL not reachable for integration tests ({exc.__class__.__name__}). "
            "Start it with `make up` or set TEST_DATABASE_URL."
        )
    _alembic("downgrade", "base")
    _alembic("upgrade", "head")
    return url


@pytest.fixture
def db_session(migrated_db: str) -> Iterator[Session]:
    from rag.cli.seed import seed_users
    from rag.db.session import get_sessionmaker

    with get_sessionmaker()() as session:
        session.execute(text("TRUNCATE users, documents, ingestion_runs, stage_timings CASCADE"))
        session.commit()
        seed_users(session, TEST_PASSWORD)
        yield session


@pytest.fixture
def client(db_session: Session) -> Iterator[TestClient]:
    from rag.api.app import create_app

    with TestClient(create_app()) as test_client:
        yield test_client


def login(client: TestClient, email: str, password: str = TEST_PASSWORD) -> str:
    response = client.post("/auth/login", data={"username": email, "password": password})
    assert response.status_code == 200, response.text
    token: str = response.json()["access_token"]
    return token


def auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}
