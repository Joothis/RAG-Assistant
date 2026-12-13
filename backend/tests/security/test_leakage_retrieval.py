"""Leakage suite: every demo user x every canary, across retrieval modes, listing and previews.

A canary is a unique string planted in exactly one restricted document. A user without access must
never receive it in any retrieved chunk (any mode, including what the reranker is shown), never see
its document in `GET /documents`, and get the same 404 bytes for its chunk as for a random id.
"""

import re
import uuid
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient
from sqlalchemy import select, text

from rag.api.app import create_app
from rag.auth.roles import Role
from rag.auth.tokens import create_access_token
from rag.cli.seed import DEMO_USERS, DemoUser, seed_users
from rag.config import get_settings
from rag.db.models import Chunk, Document, User
from rag.db.session import get_sessionmaker
from rag.index.qdrant_store import ChunkIndex
from rag.ingest.service import IngestionService
from rag.providers.embeddings import FakeEmbedder
from rag.retrieval import MODES, Retriever
from tests.conftest import TEST_PASSWORD, auth_header
from tests.integration.test_retrieval_corpus import (
    CANARIES,
    DOCS,
    corpus_parsers,
    permitted_paths,
    write_corpus,
)

pytestmark = [pytest.mark.integration, pytest.mark.security]

_WORD = re.compile(r"\w+")


class RecordingReranker:
    def __init__(self) -> None:
        self.seen: list[str] = []

    def score(self, query: str, texts: Sequence[str]) -> list[float]:
        self.seen.extend(texts)
        q = set(_WORD.findall(query.casefold()))
        return [float(len(q & set(_WORD.findall(t.casefold())))) for t in texts]


@dataclass
class World:
    client: TestClient
    retriever: Retriever
    reranker: RecordingReranker
    headers: dict[str, dict[str, str]]  # email -> auth header
    canary_chunk: dict[str, uuid.UUID]  # canary -> chunk id holding it


@pytest.fixture(scope="module")
def world(migrated_db: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[World]:
    settings = get_settings().model_copy(update={"data_dir": tmp_path_factory.mktemp("leak_data")})
    sessions = get_sessionmaker()
    with sessions() as session:
        session.execute(text("TRUNCATE users, documents, ingestion_runs, stage_timings CASCADE"))
        session.commit()
        seed_users(session, TEST_PASSWORD)

    qdrant = QdrantClient(url=settings.qdrant_url, timeout=30)
    if qdrant.collection_exists(settings.qdrant_collection):
        qdrant.delete_collection(settings.qdrant_collection)
    index = ChunkIndex(qdrant, settings.qdrant_collection, settings.embedding_dim)
    index.ensure_collection()
    embedder = FakeEmbedder(settings.embedding_dim)

    root = tmp_path_factory.mktemp("leak_corpus")
    service = IngestionService(sessions, index, embedder, settings, parsers=corpus_parsers())
    report = service.ingest_directory(root, write_corpus(root))
    assert all(o.status == "ingested" for o in report.outcomes), report.outcomes

    with sessions() as session:
        headers = {
            u.email: auth_header(create_access_token(u.id, settings))
            for u in session.scalars(select(User))
        }
        canary_chunk: dict[str, uuid.UUID] = {}
        for canary in CANARIES:
            ids = list(session.scalars(select(Chunk.id).where(Chunk.text.contains(canary))))
            assert len(ids) == 1
            canary_chunk[canary] = ids[0]

    reranker = RecordingReranker()
    retriever = Retriever(index, embedder, settings, reranker)
    with TestClient(create_app()) as client:
        yield World(client, retriever, reranker, headers, canary_chunk)
    qdrant.close()


def _queries(canary: str) -> list[str]:
    doc = next(d for d in DOCS if d.path == CANARIES[canary])
    return [canary, *doc.paragraphs, f"{doc.title} {canary}", "reference"]


@pytest.mark.parametrize("canary", sorted(CANARIES))
@pytest.mark.parametrize("user", DEMO_USERS, ids=lambda u: u.email.split("@")[0])
def test_canary_never_leaks(world: World, user: DemoUser, canary: str) -> None:
    allowed = CANARIES[canary] in permitted_paths(user.roles)

    # Retrieval, every mode, several phrasings (including the document's own text).
    found = False
    sessions = get_sessionmaker()
    with sessions() as session:
        for mode in MODES:
            for query in _queries(canary):
                world.reranker.seen.clear()
                result = world.retriever.retrieve(session, user.roles, query, mode=mode, top_k=20)
                hit = any(canary in c.text for c in result.chunks)
                found = found or hit
                if not allowed:
                    assert not hit, (mode, query)
                    assert all(canary not in t for t in world.reranker.seen), (mode, query)
                    assert world.canary_chunk[canary] not in result.candidate_ids
    assert found == allowed

    # Listing
    headers = world.headers[user.email]
    listing = world.client.get("/documents", headers=headers)
    assert listing.status_code == 200
    listed = {d["source_path"] for d in listing.json()}
    assert (CANARIES[canary] in listed) == allowed
    assert canary not in listing.text

    # Preview: forbidden is byte-identical to nonexistent.
    preview = world.client.get(f"/chunks/{world.canary_chunk[canary]}", headers=headers)
    missing = world.client.get(f"/chunks/{uuid.uuid4()}", headers=headers)
    assert missing.status_code == 404
    if allowed:
        assert preview.status_code == 200 and canary in preview.json()["text"]
    else:
        assert preview.status_code == 404
        assert preview.content == missing.content == b'{"detail":"Not found"}'
        assert canary not in preview.text


def test_suite_covers_every_demo_user_and_restricted_department() -> None:
    assert len(DEMO_USERS) == 7
    departments = {d.department for d in DOCS if d.path in CANARIES.values()}
    assert departments == {"hr", "finance", "engineering", "executive"}
    # Admin role grants no content: ada sees only what her employee role allows.
    ada = next(u for u in DEMO_USERS if u.email.startswith("ada@"))
    assert permitted_paths(ada.roles) == permitted_paths(ada.roles - {Role.ADMIN})
    assert not any(
        d.path in permitted_paths(ada.roles) for d in DOCS if d.path in CANARIES.values()
    )


def test_no_roles_means_no_results(world: World) -> None:
    with get_sessionmaker()() as session:
        for mode in MODES:
            for canary in CANARIES:
                result = world.retriever.retrieve(session, frozenset(), canary, mode=mode)
                assert result.chunks == [] and result.candidate_ids == []


def test_documents_table_matches_fixture(world: World) -> None:
    with get_sessionmaker()() as session:
        paths = set(session.scalars(select(Document.source_path)))
    assert paths == {d.path for d in DOCS}
