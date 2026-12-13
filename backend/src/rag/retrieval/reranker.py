"""Cross-encoder reranker behind a small protocol so tests can inject a fake scorer.

The real model (FastEmbed `TextCrossEncoder`) is loaded lazily on first use and shared by the
process; it never runs in tests.
"""

import threading
from collections.abc import Sequence
from functools import lru_cache
from typing import TYPE_CHECKING, Protocol

from rag.config import Settings, get_settings

if TYPE_CHECKING:
    from fastembed.rerank.cross_encoder import TextCrossEncoder


class Reranker(Protocol):
    def score(self, query: str, texts: Sequence[str]) -> list[float]:
        """One relevance score per text, same order. Higher is more relevant."""
        ...


class FastEmbedReranker:
    def __init__(self, model: str, cache_dir: str | None = None) -> None:
        self.model_name = model
        self._cache_dir = cache_dir
        self._model: TextCrossEncoder | None = None
        self._lock = threading.Lock()

    def _load(self) -> "TextCrossEncoder":
        with self._lock:
            if self._model is None:
                from fastembed.rerank.cross_encoder import TextCrossEncoder

                self._model = TextCrossEncoder(
                    model_name=self.model_name, cache_dir=self._cache_dir
                )
            return self._model

    def score(self, query: str, texts: Sequence[str]) -> list[float]:
        if not texts:
            return []
        model = self._model or self._load()
        return [float(s) for s in model.rerank(query, list(texts), batch_size=16)]


def build_reranker(settings: Settings) -> Reranker | None:
    if not settings.reranker_enabled:
        return None
    cache = str(settings.model_cache_dir) if settings.model_cache_dir else None
    return FastEmbedReranker(settings.reranker_model, cache)


@lru_cache
def get_reranker() -> Reranker | None:
    """Process-wide singleton (the model loads on the first `score` call)."""
    return build_reranker(get_settings())
