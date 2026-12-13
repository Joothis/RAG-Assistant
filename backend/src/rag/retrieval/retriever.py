"""RBAC-filtered retrieval: dense, hybrid (dense + BM25, RRF) and hybrid + cross-encoder rerank.

Order of operations (ADR 0011), each step only ever sees what the previous one allowed:

1. The ACL filter from `rag.access.qdrant_access_filter(roles)` is set on every prefetch and on
   the top-level query, so Qdrant only scores points the caller may read.
2. Candidate ids are re-checked against PostgreSQL (`readable_chunk_ids`), the source of truth,
   before any text is loaded. A stale or tampered Qdrant payload therefore cannot leak a chunk.
3. Texts and metadata are loaded from PostgreSQL for the permitted ids only (with the same SQL
   predicate again, so a concurrent ACL change between 2 and 3 cannot widen access).
4. Near-duplicates are collapsed, then the optional reranker scores the remaining candidates and
   the best `top_k` are returned.

Only query embeddings are cached (they contain no document text). There is no result cache.
"""

import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from dataclasses import replace
from functools import lru_cache

from qdrant_client import models
from sqlalchemy import select
from sqlalchemy.orm import Session

from rag.access import qdrant_access_filter, readable_chunk_ids, readable_document_clause
from rag.auth.roles import Role
from rag.config import Settings, get_settings
from rag.db.models import Chunk, Document
from rag.index.qdrant_store import BM25_MODEL, DENSE, SPARSE, ChunkIndex
from rag.log import get_logger
from rag.providers.embeddings import Embedder
from rag.retrieval.dedup import collapse_near_duplicates
from rag.retrieval.reranker import Reranker
from rag.retrieval.types import MODES, Mode, RetrievalResult, RetrievedChunk

log = get_logger(__name__)


class QueryEmbeddingCache:
    """Small thread-safe LRU of query text -> vector. Holds user questions, never document text."""

    def __init__(self, embedder: Embedder, max_size: int = 512) -> None:
        self._embedder = embedder
        self._max_size = max_size
        self._items: OrderedDict[str, list[float]] = OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def get(self, text: str) -> list[float]:
        with self._lock:
            vector = self._items.get(text)
            if vector is not None:
                self._items.move_to_end(text)
                self.hits += 1
                return vector
        vector = self._embedder.embed_query(text)
        with self._lock:
            self.misses += 1
            self._items[text] = vector
            self._items.move_to_end(text)
            while len(self._items) > self._max_size:
                self._items.popitem(last=False)
        return vector


class Retriever:
    def __init__(
        self,
        index: ChunkIndex,
        embedder: Embedder,
        settings: Settings,
        reranker: Reranker | None = None,
        *,
        query_cache_size: int = 512,
    ) -> None:
        self.index = index
        self.settings = settings
        self.reranker = reranker
        self.query_vectors = QueryEmbeddingCache(embedder, query_cache_size)

    @property
    def default_mode(self) -> Mode:
        return "hybrid_rerank" if self.reranker is not None else "hybrid"

    def retrieve(
        self,
        session: Session,
        roles: Collection[Role],
        question: str,
        *,
        mode: Mode | None = None,
        top_k: int | None = None,
        prefetch_k: int | None = None,
    ) -> RetrievalResult:
        """Return the best chunks `roles` may read. `roles` must come from PostgreSQL."""
        mode = mode or self.default_mode
        if mode not in MODES:
            raise ValueError(f"unknown retrieval mode {mode!r}")
        if mode == "hybrid_rerank" and self.reranker is None:
            raise ValueError("mode 'hybrid_rerank' needs a reranker (RERANKER_ENABLED=false?)")
        top_k = top_k or self.settings.retrieval_top_k
        prefetch_k = max(prefetch_k or self.settings.retrieval_prefetch_k, top_k)

        result = RetrievalResult(mode=mode)
        role_set = frozenset(roles)
        if not role_set or not question.strip():
            return result  # deny by default: no roles, no search

        with _stage(result, "embed"):
            vector = self.query_vectors.get(question)

        with _stage(result, "search"):
            candidates = self._search(role_set, question, vector, mode, prefetch_k)
        result.candidate_ids = [cid for cid, _ in candidates]

        with _stage(result, "acl_recheck"):
            permitted = readable_chunk_ids(session, role_set, result.candidate_ids)
            result.dropped_by_recheck = len(result.candidate_ids) - len(permitted)
            ranked = self._load(session, role_set, [c for c in candidates if c[0] in permitted])

        ranked, result.dropped_as_duplicate = collapse_near_duplicates(ranked, lambda c: c.text)

        reranker = self.reranker if mode == "hybrid_rerank" else None
        if reranker is not None and ranked:
            with _stage(result, "rerank"):
                scores = reranker.score(question, [c.text for c in ranked])
            if len(scores) != len(ranked):
                raise RuntimeError("reranker returned a different number of scores")
            rescored = [
                _with_rerank(chunk, score) for chunk, score in zip(ranked, scores, strict=True)
            ]
            # Stable sort: ties keep the fused order.
            ranked = sorted(rescored, key=lambda c: c.relevance, reverse=True)

        result.chunks = ranked[:top_k]
        log.info(
            "retrieval",
            mode=mode,
            candidates=len(result.candidate_ids),
            dropped_by_recheck=result.dropped_by_recheck,
            dropped_as_duplicate=result.dropped_as_duplicate,
            returned=len(result.chunks),
            chunk_ids=[str(c) for c in result.chunk_ids],
            **{f"{k}_ms": v for k, v in result.durations_ms.items()},
        )
        if result.dropped_by_recheck:
            # Qdrant returned something PostgreSQL denies: index drift or tampering. Not leaked.
            log.warning(
                "retrieval_acl_drift",
                dropped=result.dropped_by_recheck,
                candidate_ids=[str(c) for c in result.candidate_ids if c not in permitted],
            )
        return result

    # ----------------------------------------------------------------- steps
    def _search(
        self,
        roles: frozenset[Role],
        question: str,
        vector: list[float],
        mode: Mode,
        limit: int,
    ) -> list[tuple[uuid.UUID, float]]:
        acl = qdrant_access_filter(roles)
        client, collection = self.index.client, self.index.collection
        if mode == "dense":
            response = client.query_points(
                collection,
                query=vector,
                using=DENSE,
                query_filter=acl,
                limit=limit,
                with_payload=False,
            )
        else:
            # The filter is set on each prefetch explicitly, not only inherited from the top level,
            # so the guarantee does not depend on Qdrant's merge behaviour.
            response = client.query_points(
                collection,
                prefetch=[
                    models.Prefetch(query=vector, using=DENSE, filter=acl, limit=limit),
                    models.Prefetch(
                        query=models.Document(text=question, model=BM25_MODEL),
                        using=SPARSE,
                        filter=acl,
                        limit=limit,
                    ),
                ],
                query=models.FusionQuery(fusion=models.Fusion.RRF),
                query_filter=acl,
                limit=limit,
                with_payload=False,
            )
        return [(uuid.UUID(str(p.id)), float(p.score)) for p in response.points]

    @staticmethod
    def _load(
        session: Session, roles: frozenset[Role], candidates: list[tuple[uuid.UUID, float]]
    ) -> list[RetrievedChunk]:
        if not candidates:
            return []
        rows = session.execute(
            select(Chunk, Document.title, Document.source_path)
            .join(Document, Document.id == Chunk.document_id)
            .where(Chunk.id.in_([cid for cid, _ in candidates]), readable_document_clause(roles))
        ).all()
        by_id = {chunk.id: (chunk, title, path) for chunk, title, path in rows}
        out: list[RetrievedChunk] = []
        for cid, score in candidates:  # keep Qdrant's ranking
            row = by_id.get(cid)
            if row is None:
                continue
            chunk, title, path = row
            out.append(
                RetrievedChunk(
                    chunk_id=chunk.id,
                    document_id=chunk.document_id,
                    title=title,
                    source_path=path,
                    text=chunk.text,
                    score=score,
                    rerank_score=None,
                    page_start=chunk.page_start,
                    page_end=chunk.page_end,
                    section_path=chunk.section_path,
                    sheet_name=chunk.sheet_name,
                    cell_range=chunk.cell_range,
                    chunk_type=chunk.chunk_type,
                    injection_flag=chunk.injection_flag,
                )
            )
        return out


def _with_rerank(chunk: RetrievedChunk, score: float) -> RetrievedChunk:
    return replace(chunk, rerank_score=float(score))


@contextmanager
def _stage(result: RetrievalResult, name: str) -> Iterator[None]:
    start = time.perf_counter()
    try:
        yield
    finally:
        result.durations_ms[name] = round(
            result.durations_ms.get(name, 0.0) + (time.perf_counter() - start) * 1000, 2
        )


def build_retriever(settings: Settings) -> Retriever:
    from rag.index.qdrant_store import get_chunk_index
    from rag.providers.embeddings import get_embedder
    from rag.retrieval.reranker import get_reranker

    return Retriever(get_chunk_index(), get_embedder(), settings, get_reranker())


@lru_cache
def get_retriever() -> Retriever:
    """Process-wide retriever (shares the query-embedding cache and the lazy reranker)."""
    return build_retriever(get_settings())
