"""Retrieval pieces that need no services: dedup, query cache, mode checks, lazy reranker."""

import uuid
from collections.abc import Sequence
from dataclasses import replace
from typing import Any, cast

import pytest
from sqlalchemy.orm import Session

from rag.auth.roles import Role
from rag.config import Settings
from rag.index.qdrant_store import ChunkIndex
from rag.providers.embeddings import FakeEmbedder
from rag.retrieval import FastEmbedReranker, Retriever
from rag.retrieval.dedup import collapse_near_duplicates, dedup_key, normalise
from rag.retrieval.reranker import build_reranker
from rag.retrieval.retriever import QueryEmbeddingCache
from rag.retrieval.types import RetrievedChunk


class Explodes:
    """Stands in for Qdrant / the DB session: any use fails the test."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"unexpected access to {name}")


class CountingEmbedder(FakeEmbedder):
    def __init__(self) -> None:
        super().__init__(16)
        self.calls = 0

    def embed_query(self, text: str) -> list[float]:
        self.calls += 1
        return super().embed_query(text)


class ConstantReranker:
    def score(self, query: str, texts: Sequence[str]) -> list[float]:
        return [0.0] * len(texts)


def make_retriever(settings: Settings, reranker: ConstantReranker | None = None) -> Retriever:
    return Retriever(cast(ChunkIndex, Explodes()), FakeEmbedder(16), settings, reranker)


def test_normalise_and_key_ignore_case_punctuation_and_whitespace() -> None:
    assert normalise("  Passwords, must\n\nbe ROTATED!  ") == "passwords must be rotated"
    assert dedup_key("A b.") == dedup_key("a   B")
    long_a = "x " * 300 + "middle one " + "y " * 300
    long_b = "x " * 300 + "middle two " + "y " * 300
    assert dedup_key(long_a) == dedup_key(long_b)  # same head and tail: near-duplicate
    assert dedup_key("header\nrow 1") != dedup_key("header\nrow 2")


def test_collapse_keeps_first_of_each_group_in_order() -> None:
    items = ["Policy A.", "other", "policy a", "Other!", "third"]
    kept, dropped = collapse_near_duplicates(items, lambda s: s)
    assert kept == ["Policy A.", "other", "third"]
    assert dropped == 2


def test_query_embedding_cache_is_lru() -> None:
    embedder = CountingEmbedder()
    cache = QueryEmbeddingCache(embedder, max_size=2)
    first = cache.get("a")
    assert cache.get("a") == first and embedder.calls == 1
    cache.get("b")
    cache.get("c")  # evicts "a"
    cache.get("a")
    assert embedder.calls == 4 and cache.hits == 1 and cache.misses == 4


@pytest.mark.parametrize("roles", [frozenset(), set()])
def test_no_roles_returns_empty_without_touching_any_store(
    settings: Settings, roles: frozenset[Role]
) -> None:
    retriever = make_retriever(settings)
    result = retriever.retrieve(cast(Session, Explodes()), roles, "salary bands", mode="hybrid")
    assert result.chunks == [] and result.candidate_ids == []
    assert retriever.query_vectors.misses == 0


def test_blank_question_returns_empty(settings: Settings) -> None:
    result = make_retriever(settings).retrieve(
        cast(Session, Explodes()), {Role.EMPLOYEE}, "   ", mode="dense"
    )
    assert result.chunks == []


def test_mode_validation(settings: Settings) -> None:
    no_reranker = make_retriever(settings)
    assert no_reranker.default_mode == "hybrid"
    assert make_retriever(settings, ConstantReranker()).default_mode == "hybrid_rerank"
    with pytest.raises(ValueError, match="needs a reranker"):
        no_reranker.retrieve(cast(Session, Explodes()), {Role.EMPLOYEE}, "q", mode="hybrid_rerank")
    with pytest.raises(ValueError, match="unknown retrieval mode"):
        no_reranker.retrieve(cast(Session, Explodes()), {Role.EMPLOYEE}, "q", mode="bm25")  # type: ignore[arg-type]


def test_reranker_is_lazy_and_optional(settings: Settings) -> None:
    reranker = FastEmbedReranker("Xenova/ms-marco-MiniLM-L-6-v2")
    assert reranker._model is None  # nothing loaded or downloaded at construction
    assert reranker.score("q", []) == []
    assert reranker._model is None
    assert build_reranker(settings.model_copy(update={"reranker_enabled": False})) is None
    enabled = build_reranker(settings.model_copy(update={"reranker_enabled": True}))
    assert isinstance(enabled, FastEmbedReranker) and enabled._model is None


def test_relevance_prefers_rerank_score() -> None:
    base = RetrievedChunk(
        chunk_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        title="t",
        source_path="p",
        text="x",
        score=0.5,
        rerank_score=None,
        page_start=None,
        page_end=None,
        section_path=None,
        sheet_name=None,
        cell_range=None,
        chunk_type="text",
        injection_flag=False,
    )
    assert base.relevance == 0.5
    assert replace(base, rerank_score=-3.0).relevance == -3.0
