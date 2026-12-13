"""RBAC-filtered retrieval against real PostgreSQL + Qdrant (fake embedder, fake reranker)."""

import re
import uuid
from collections.abc import Sequence
from pathlib import Path

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from rag.auth.roles import Role
from rag.cli.seed import DEMO_USERS
from rag.config import Settings
from rag.db.models import Chunk, Document, DocumentAcl
from rag.db.session import get_sessionmaker
from rag.index.qdrant_store import ChunkIndex
from rag.ingest.service import IngestionService
from rag.providers.embeddings import FakeEmbedder
from rag.retrieval import MODES, Mode, Retriever
from tests.integration.test_retrieval_corpus import (
    ALL_ROLES,
    CANARIES,
    GENERIC_QUERIES,
    SECURITY_POLICY,
    corpus_parsers,
    permitted_paths,
    write_corpus,
)

pytestmark = pytest.mark.integration

_WORD = re.compile(r"\w+")


class RecordingReranker:
    """Scores by query-token overlap and records every text it was shown."""

    def __init__(self) -> None:
        self.seen: list[str] = []

    def score(self, query: str, texts: Sequence[str]) -> list[float]:
        self.seen.extend(texts)
        q = set(_WORD.findall(query.casefold()))
        return [float(len(q & set(_WORD.findall(t.casefold())))) - 5.0 for t in texts]


@pytest.fixture
def ingested(
    db_session: Session, index: ChunkIndex, test_settings: Settings, tmp_path: Path
) -> IngestionService:
    root = tmp_path / "rcorpus"
    manifest = write_corpus(root)
    service = IngestionService(
        get_sessionmaker(),
        index,
        FakeEmbedder(test_settings.embedding_dim),
        test_settings,
        parsers=corpus_parsers(),
    )
    report = service.ingest_directory(root, manifest)
    assert all(o.status == "ingested" for o in report.outcomes), report.outcomes
    return service


@pytest.fixture
def reranker() -> RecordingReranker:
    return RecordingReranker()


@pytest.fixture
def retriever(
    ingested: IngestionService,
    index: ChunkIndex,
    test_settings: Settings,
    reranker: RecordingReranker,
) -> Retriever:
    return Retriever(index, FakeEmbedder(test_settings.embedding_dim), test_settings, reranker)


def doc_paths(session: Session) -> dict[uuid.UUID, str]:
    return {d.id: d.source_path for d in session.scalars(select(Document))}


def chunk_ids_of(session: Session, path: str) -> set[uuid.UUID]:
    return set(session.scalars(select(Chunk.id).join(Document).where(Document.source_path == path)))


@pytest.mark.parametrize("mode", MODES)
def test_each_role_gets_only_permitted_chunks(
    retriever: Retriever, db_session: Session, mode: Mode
) -> None:
    paths = doc_paths(db_session)
    for user in DEMO_USERS:
        allowed = permitted_paths(user.roles)
        for query in (*GENERIC_QUERIES, *CANARIES):
            result = retriever.retrieve(db_session, user.roles, query, mode=mode, top_k=20)
            got = {paths[c.document_id] for c in result.chunks}
            assert got <= allowed, (user.email, mode, query, got - allowed)
            assert {c.source_path for c in result.chunks} <= allowed
            assert result.dropped_by_recheck == 0  # Qdrant and Postgres agree
            assert set(result.chunk_ids) <= set(result.candidate_ids)
        # Recall sanity: each readable canary is found by its own string.
        for canary, path in CANARIES.items():
            if path in allowed:
                result = retriever.retrieve(db_session, user.roles, canary, mode=mode, top_k=20)
                assert any(canary in c.text for c in result.chunks), (user.email, mode, canary)


@pytest.mark.parametrize("mode", MODES)
def test_tampered_qdrant_payload_is_caught_by_postgres_recheck(
    retriever: Retriever,
    index: ChunkIndex,
    db_session: Session,
    reranker: RecordingReranker,
    mode: Mode,
) -> None:
    hr_doc = db_session.scalar(
        select(Document).where(Document.source_path == "hr/salary_bands.pdf")
    )
    assert hr_doc is not None
    # Simulate drift or tampering: Qdrant now claims everyone may read the HR document.
    index.client.set_payload(
        index.collection,
        payload={"allowed_roles": sorted(r.value for r in ALL_ROLES)},
        points=[str(c) for c in chunk_ids_of(db_session, hr_doc.source_path)],
        wait=True,
    )
    emma = frozenset({Role.EMPLOYEE})
    canary = "CANARY-RT-HRBANDS-5D1"
    result = retriever.retrieve(db_session, emma, canary, mode=mode, top_k=20)

    hr_chunks = chunk_ids_of(db_session, hr_doc.source_path)
    assert hr_chunks & set(result.candidate_ids), "Qdrant should have been fooled"
    assert not hr_chunks & set(result.chunk_ids)
    assert result.dropped_by_recheck == len(hr_chunks & set(result.candidate_ids))
    assert all(canary not in c.text for c in result.chunks)
    # The reranker never saw the forbidden text: the recheck runs before it.
    assert all(canary not in t for t in reranker.seen)


def test_tampered_status_on_superseded_doc_is_caught(
    retriever: Retriever, index: ChunkIndex, db_session: Session
) -> None:
    old = "general/expense_policy_v1.pdf"
    ids = chunk_ids_of(db_session, old)
    index.client.set_payload(
        index.collection, payload={"status": "active"}, points=[str(c) for c in ids], wait=True
    )
    result = retriever.retrieve(
        db_session, frozenset({Role.EMPLOYEE}), "OLDRULE7731 meal allowance", mode="hybrid"
    )
    assert ids & set(result.candidate_ids)
    assert not ids & set(result.chunk_ids)


def test_superseded_documents_are_excluded(retriever: Retriever, db_session: Session) -> None:
    old = db_session.scalar(
        select(Document).where(Document.source_path == "general/expense_policy_v1.pdf")
    )
    assert old is not None and old.status == "superseded"
    for mode in MODES:
        result = retriever.retrieve(
            db_session, ALL_ROLES, "OLDRULE7731 meal allowance per day", mode=mode, top_k=20
        )
        paths = {c.source_path for c in result.chunks}
        assert "general/expense_policy_v1.pdf" not in paths
        assert set(result.candidate_ids).isdisjoint(chunk_ids_of(db_session, old.source_path))
        assert "general/expense_policy_v2.pdf" in paths


def test_near_duplicate_documents_do_not_crowd_results(
    retriever: Retriever, db_session: Session
) -> None:
    result = retriever.retrieve(
        db_session, frozenset({Role.EMPLOYEE}), SECURITY_POLICY[0], mode="hybrid_rerank", top_k=4
    )
    texts = [c.text for c in result.chunks]
    assert texts.count(SECURITY_POLICY[0]) == 1
    assert result.dropped_as_duplicate >= 1
    assert len(texts) == len(set(texts))


def test_rerank_orders_by_reranker_and_fills_metadata(
    retriever: Retriever, db_session: Session
) -> None:
    result = retriever.retrieve(
        db_session, frozenset({Role.EMPLOYEE}), "hotel cap Tier 1 cities", top_k=3
    )
    assert result.mode == "hybrid_rerank"
    assert len(result.chunks) == 3
    scores = [c.rerank_score for c in result.chunks]
    assert all(s is not None for s in scores)
    assert scores == sorted(scores, reverse=True)  # type: ignore[type-var]
    top = result.chunks[0]
    assert top.source_path == "general/handbook.pdf" and top.title == "Employee Handbook"
    assert top.page_start == 1 and top.section_path == "Section 1" and top.chunk_type == "text"
    assert top.injection_flag is False and top.relevance == top.rerank_score
    assert set(result.durations_ms) >= {"embed", "search", "acl_recheck", "rerank"}
    assert result.durations_ms["search"] > 0


@pytest.mark.parametrize("mode", ["dense", "hybrid"])
def test_modes_without_rerank_leave_rerank_score_empty(
    retriever: Retriever, db_session: Session, reranker: RecordingReranker, mode: Mode
) -> None:
    result = retriever.retrieve(db_session, frozenset({Role.EMPLOYEE}), "password", mode=mode)
    assert result.chunks and all(c.rerank_score is None for c in result.chunks)
    assert reranker.seen == []
    assert result.durations_ms["rerank"] == 0.0


def test_acl_narrowing_in_postgres_wins_over_a_stale_qdrant_payload(
    retriever: Retriever, db_session: Session
) -> None:
    """Postgres is the source of truth: revoke there only, Qdrant keeps the old ACL."""
    doc = db_session.scalar(
        select(Document).where(Document.source_path == "finance/budget_2027.pdf")
    )
    assert doc is not None
    fiona = frozenset({Role.EMPLOYEE, Role.FINANCE})
    canary = "CANARY-RT-FIN-9C2"
    assert any(canary in c.text for c in retriever.retrieve(db_session, fiona, canary).chunks)
    db_session.execute(
        delete(DocumentAcl).where(
            DocumentAcl.document_id == doc.id, DocumentAcl.role == Role.FINANCE
        )
    )
    db_session.commit()
    for mode in MODES:
        result = retriever.retrieve(db_session, fiona, canary, mode=mode, top_k=20)
        assert all(canary not in c.text for c in result.chunks)
        assert result.dropped_by_recheck >= 1  # Qdrant still offered it
