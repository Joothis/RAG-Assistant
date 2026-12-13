"""Result types returned by the retriever. Only chunks the caller may read ever appear here."""

import uuid
from dataclasses import dataclass, field
from typing import Literal

Mode = Literal["dense", "hybrid", "hybrid_rerank"]
MODES: tuple[Mode, ...] = ("dense", "hybrid", "hybrid_rerank")
STAGES: tuple[str, ...] = ("embed", "search", "acl_recheck", "rerank")


@dataclass(frozen=True, slots=True)
class RetrievedChunk:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    title: str
    source_path: str
    text: str
    score: float  # Qdrant score: cosine (dense) or RRF (hybrid)
    rerank_score: float | None
    page_start: int | None
    page_end: int | None
    section_path: str | None
    sheet_name: str | None
    cell_range: str | None
    chunk_type: str
    injection_flag: bool

    @property
    def relevance(self) -> float:
        """The score a relevance gate should compare: the reranker's when present."""
        return self.rerank_score if self.rerank_score is not None else self.score


@dataclass(slots=True)
class RetrievalResult:
    mode: Mode
    chunks: list[RetrievedChunk] = field(default_factory=list)
    # Ids Qdrant returned (already ACL-filtered there), before the PostgreSQL recheck.
    candidate_ids: list[uuid.UUID] = field(default_factory=list)
    # Candidates the PostgreSQL recheck removed. Non-zero means Qdrant drifted from Postgres.
    dropped_by_recheck: int = 0
    # Readable candidates collapsed as near-duplicates of a better-ranked chunk.
    dropped_as_duplicate: int = 0
    durations_ms: dict[str, float] = field(default_factory=lambda: dict.fromkeys(STAGES, 0.0))

    @property
    def chunk_ids(self) -> list[uuid.UUID]:
        return [c.chunk_id for c in self.chunks]

    @property
    def top_relevance(self) -> float | None:
        return max((c.relevance for c in self.chunks), default=None)
