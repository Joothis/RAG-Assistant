"""Relevance gate: decide "I don't know" before generation (ADR 0014).

The gate compares each chunk's reranker score (a cross-encoder logit, roughly -11..+11 for
ms-marco-MiniLM) with `Settings.relevance_threshold`. Chunks below it are dropped so the model
never sees weakly related text. If nothing survives, the answer is "I don't know" with
`no_relevant_context`, which is also exactly what a forbidden document looks like to the user.

Without a reranker score the fused/dense score is used instead. Its scale is different (RRF is
about 0.01-0.05, cosine 0..1), so it is compared with `fused_threshold`; when that is None the
gate cannot judge fused-only chunks and keeps them (documented limitation: with the reranker off,
only an empty retrieval yields "I don't know").
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

from rag.guards.codes import Decision, Reason


class ScoredChunk(Protocol):
    @property
    def score(self) -> float: ...

    @property
    def rerank_score(self) -> float | None: ...


@dataclass(frozen=True, slots=True)
class RelevanceDecision[C: ScoredChunk]:
    passed: bool
    decision: Decision | None  # DONT_KNOW when not passed
    reason_code: Reason | None
    kept: list[C] = field(default_factory=list)
    dropped: int = 0
    best_score: float | None = None  # best gate score seen (rerank when present)


def gate_score(chunk: ScoredChunk) -> float:
    return chunk.rerank_score if chunk.rerank_score is not None else chunk.score


def relevance_gate[C: ScoredChunk](
    chunks: Sequence[C], threshold: float, *, fused_threshold: float | None = None
) -> RelevanceDecision[C]:
    """Keep chunks whose score clears the threshold, in their original order."""
    kept: list[C] = []
    for chunk in chunks:
        if chunk.rerank_score is not None:
            if chunk.rerank_score >= threshold:
                kept.append(chunk)
        elif fused_threshold is None or chunk.score >= fused_threshold:
            kept.append(chunk)
    best = max((gate_score(c) for c in chunks), default=None)
    if not kept:
        return RelevanceDecision(
            passed=False,
            decision=Decision.DONT_KNOW,
            reason_code=Reason.NO_RELEVANT_CONTEXT,
            kept=[],
            dropped=len(chunks),
            best_score=best,
        )
    return RelevanceDecision(
        passed=True,
        decision=None,
        reason_code=None,
        kept=kept,
        dropped=len(chunks) - len(kept),
        best_score=best,
    )
