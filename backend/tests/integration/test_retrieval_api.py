"""GET /documents and GET /chunks/{id} obey the access rule; forbidden == nonexistent."""

import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from rag.api.app import create_app
from rag.auth.tokens import create_access_token
from rag.cli.seed import DEMO_USERS
from rag.config import Settings
from rag.db.models import Chunk, Document, User
from rag.db.session import get_sessionmaker
from rag.index.qdrant_store import ChunkIndex
from rag.ingest.service import IngestionService
from rag.providers.embeddings import FakeEmbedder
from tests.conftest import auth_header
from tests.integration.test_retrieval_corpus import (
    DOCS,
    SUPERSEDED,
    corpus_parsers,
    permitted_paths,
    write_corpus,
)

pytestmark = pytest.mark.integration

NOT_FOUND = b'{"detail":"Not found"}'


@pytest.fixture
def api(
    db_session: Session, index: ChunkIndex, test_settings: Settings, tmp_path: Path
) -> Iterator[TestClient]:
    root = tmp_path / "rcorpus"
    manifest = write_corpus(root)
    service = IngestionService(
        get_sessionmaker(),
        index,
        FakeEmbedder(test_settings.embedding_dim),
        test_settings,
        parsers=corpus_parsers(),
    )
    service.ingest_directory(root, manifest)
    with TestClient(create_app()) as client:
        yield client


def token_for(session: Session, settings: Settings, email: str) -> dict[str, str]:
    user = session.scalar(select(User).where(User.email == email))
    assert user is not None
    return auth_header(create_access_token(user.id, settings))


def chunk_by_path(session: Session) -> dict[str, uuid.UUID]:
    rows = session.execute(select(Document.source_path, Chunk.id).join(Chunk)).all()
    return {path: cid for path, cid in rows}


def test_listing_shows_exactly_the_readable_documents(
    api: TestClient, db_session: Session, settings: Settings
) -> None:
    titles = {d.path: d.title for d in DOCS}
    for user in DEMO_USERS:
        response = api.get("/documents", headers=token_for(db_session, settings, user.email))
        assert response.status_code == 200
        body = response.json()
        assert {d["source_path"] for d in body} == permitted_paths(user.roles), user.email
        assert all(d["status"] == "active" for d in body)
        assert all(d["title"] == titles[d["source_path"]] for d in body)
        assert set(body[0]) == {
            "id",
            "title",
            "source_path",
            "department",
            "classification",
            "file_type",
            "page_count",
            "effective_date",
            "status",
        }


def test_preview_obeys_rule_and_denials_are_byte_identical(
    api: TestClient, db_session: Session, settings: Settings
) -> None:
    chunks = chunk_by_path(db_session)
    for user in DEMO_USERS:
        headers = token_for(db_session, settings, user.email)
        allowed = permitted_paths(user.roles)
        denials = [
            api.get(f"/chunks/{uuid.uuid4()}", headers=headers),  # nonexistent
            api.get("/chunks/not-a-uuid", headers=headers),  # malformed
        ]
        for path, cid in chunks.items():
            response = api.get(f"/chunks/{cid}", headers=headers)
            if path in allowed:
                assert response.status_code == 200, (user.email, path)
                body = response.json()
                assert body["chunk_id"] == str(cid) and body["source_path"] == path
                assert body["text"] and body["page_start"] is not None
            else:
                assert path in SUPERSEDED or not any(
                    d.roles & user.roles for d in DOCS if d.path == path
                )
                denials.append(response)
        assert len(denials) > 2
        for response in denials:
            assert response.status_code == 404
            assert response.content == NOT_FOUND
            assert response.headers["content-type"] == denials[0].headers["content-type"]
            assert response.headers["content-length"] == denials[0].headers["content-length"]


def test_content_endpoints_need_authentication(api: TestClient, db_session: Session) -> None:
    cid = next(iter(chunk_by_path(db_session).values()))
    assert api.get("/documents").status_code == 401
    assert api.get(f"/chunks/{cid}").status_code == 401
