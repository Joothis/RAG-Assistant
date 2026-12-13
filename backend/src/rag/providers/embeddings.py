"""Embedding providers behind one interface, selected by config.

- fastembed: ONNX models in-process (default; fast on CPU).
- openai_compatible: any /v1/embeddings endpoint, including Ollama (http://host:11434/v1).
- fake: deterministic hashing vectors for tests; no model download.
"""

import hashlib
import math
from collections.abc import Sequence
from functools import lru_cache
from typing import Protocol

import httpx

from rag.config import Settings, get_settings


class Embedder(Protocol):
    @property
    def dim(self) -> int: ...

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class FastEmbedEmbedder:
    def __init__(self, model: str, dim: int, cache_dir: str | None = None) -> None:
        from fastembed import TextEmbedding

        self._model = TextEmbedding(model_name=model, cache_dir=cache_dir)
        self._dim = dim

    @property
    def dim(self) -> int:
        return self._dim

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [[float(x) for x in v] for v in self._model.embed(list(texts), batch_size=16)]

    def embed_query(self, text: str) -> list[float]:
        return [float(x) for x in next(iter(self._model.query_embed([text])))]


class OpenAICompatibleEmbedder:
    def __init__(self, base_url: str, model: str, dim: int, api_key: str | None = None) -> None:
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {api_key or 'unused'}"},
            timeout=120.0,
        )
        self._model = model
        self._dim = dim

    @property
    def dim(self) -> int:
        return self._dim

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for start in range(0, len(texts), 32):
            batch = list(texts[start : start + 32])
            response = self._client.post("/embeddings", json={"model": self._model, "input": batch})
            response.raise_for_status()
            data = sorted(response.json()["data"], key=lambda item: item["index"])
            out.extend([list(map(float, item["embedding"])) for item in data])
        return out

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]


class FakeEmbedder:
    """Deterministic bag-of-words hashing into a unit vector. Similar texts get similar vectors."""

    def __init__(self, dim: int = 64) -> None:
        self._dim = dim

    @property
    def dim(self) -> int:
        return self._dim

    def _vector(self, text: str) -> list[float]:
        vec = [0.0] * self._dim
        for token in text.lower().split():
            digest = hashlib.sha256(token.encode()).digest()
            vec[int.from_bytes(digest[:4], "big") % self._dim] += 1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._vector(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vector(text)


def build_embedder(settings: Settings) -> Embedder:
    if settings.embedding_provider == "fake":
        return FakeEmbedder(settings.embedding_dim)
    if settings.embedding_provider == "openai_compatible":
        if not settings.embedding_base_url:
            raise ValueError("EMBEDDING_BASE_URL is required for the openai_compatible provider")
        key = settings.embedding_api_key.get_secret_value() if settings.embedding_api_key else None
        return OpenAICompatibleEmbedder(
            settings.embedding_base_url, settings.embedding_model, settings.embedding_dim, key
        )
    cache = str(settings.model_cache_dir) if settings.model_cache_dir else None
    return FastEmbedEmbedder(settings.embedding_model, settings.embedding_dim, cache)


@lru_cache
def get_embedder() -> Embedder:
    return build_embedder(get_settings())
