"""Qdrant collection for chunks: one dense vector and one BM25 sparse vector per chunk.

Payload carries only what filtering needs (ids, ACL, status, department, classification). Chunk
text lives in PostgreSQL, the source of truth. BM25 is computed server-side by Qdrant from
`models.Document(model="Qdrant/bm25")`, with IDF applied by the collection (ADR 0009).

Points are written with status `pending` and switched to the document's real status only after
PostgreSQL commits (ADR 0010), so the payload filter never admits more than PostgreSQL does.
"""

import uuid
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from functools import lru_cache

from qdrant_client import QdrantClient, models

from rag.config import get_settings

DENSE = "dense"
SPARSE = "bm25"
BM25_MODEL = "Qdrant/bm25"


PENDING = "pending"  # status of points whose PostgreSQL rows are not committed yet
_SCROLL_PAGE = 1_000


@dataclass(frozen=True)
class DocPayload:
    """The document-level, access-relevant part of every point's payload."""

    allowed_roles: tuple[str, ...]
    status: str
    department: str
    classification: str

    def as_dict(self) -> dict[str, object]:
        return {
            "allowed_roles": list(self.allowed_roles),
            "status": self.status,
            "department": self.department,
            "classification": self.classification,
        }

    def narrowest(self, other: "DocPayload") -> "DocPayload":
        """A payload no broader than either `self` or `other` (roles intersected, and a
        non-active status wins). Used as the interim state while PostgreSQL commits."""
        roles = tuple(sorted(set(self.allowed_roles) & set(other.allowed_roles)))
        if self.status == other.status or self.status != "active":
            status = self.status
        else:
            status = other.status
        return DocPayload(roles, status, other.department, other.classification)

    def matches(self, payload: dict[str, object]) -> bool:
        return (
            payload.get("allowed_roles") == list(self.allowed_roles)
            and payload.get("status") == self.status
            and payload.get("department") == self.department
            and payload.get("classification") == self.classification
        )


@dataclass(frozen=True)
class PointInput:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    text: str
    dense: list[float]
    allowed_roles: list[str]
    status: str
    department: str
    classification: str
    injection_flag: bool


class ChunkIndex:
    def __init__(self, client: QdrantClient, collection: str, dim: int) -> None:
        self.client = client
        self.collection = collection
        self.dim = dim

    def ensure_collection(self) -> None:
        if self.client.collection_exists(self.collection):
            info = self.client.get_collection(self.collection)
            vectors = info.config.params.vectors
            size = vectors[DENSE].size if isinstance(vectors, dict) else None
            if size != self.dim:
                raise RuntimeError(
                    f"Qdrant collection '{self.collection}' has dense size {size}, expected "
                    f"{self.dim}. Re-index after changing the embedding model."
                )
            return
        self.client.create_collection(
            self.collection,
            vectors_config={
                DENSE: models.VectorParams(size=self.dim, distance=models.Distance.COSINE)
            },
            sparse_vectors_config={SPARSE: models.SparseVectorParams(modifier=models.Modifier.IDF)},
        )
        for field in ("allowed_roles", "status", "document_id", "department"):
            self.client.create_payload_index(
                self.collection, field, field_schema=models.PayloadSchemaType.KEYWORD
            )

    def upsert(self, points: Sequence[PointInput]) -> None:
        for start in range(0, len(points), 64):
            batch = points[start : start + 64]
            self.client.upsert(
                self.collection,
                wait=True,
                points=[
                    models.PointStruct(
                        id=str(p.chunk_id),
                        vector={
                            DENSE: p.dense,
                            SPARSE: models.Document(text=p.text, model=BM25_MODEL),
                        },
                        payload={
                            "chunk_id": str(p.chunk_id),
                            "document_id": str(p.document_id),
                            "allowed_roles": p.allowed_roles,
                            "status": p.status,
                            "department": p.department,
                            "classification": p.classification,
                            "injection_flag": p.injection_flag,
                        },
                    )
                    for p in batch
                ],
            )

    def delete_points(self, chunk_ids: Sequence[uuid.UUID]) -> None:
        if chunk_ids:
            self.client.delete(
                self.collection,
                points_selector=models.PointIdsList(points=[str(c) for c in chunk_ids]),
                wait=True,
            )

    def delete_document(self, document_id: uuid.UUID) -> None:
        self.client.delete(
            self.collection,
            points_selector=models.FilterSelector(filter=_doc_filter(document_id)),
            wait=True,
        )

    def set_document_payload(
        self,
        document_id: uuid.UUID,
        *,
        allowed_roles: list[str],
        status: str,
        department: str,
        classification: str,
    ) -> None:
        self.client.set_payload(
            self.collection,
            payload={
                "allowed_roles": allowed_roles,
                "status": status,
                "department": department,
                "classification": classification,
            },
            points=models.FilterSelector(filter=_doc_filter(document_id)),
            wait=True,
        )

    def set_state(self, document_id: uuid.UUID, state: DocPayload) -> None:
        """Overwrite the access payload of every point of one document."""
        self.client.set_payload(
            self.collection,
            payload=state.as_dict(),
            points=models.FilterSelector(filter=_doc_filter(document_id)),
            wait=True,
        )

    def set_points_payload(
        self, chunk_ids: Sequence[uuid.UUID], payload: dict[str, object]
    ) -> None:
        if chunk_ids:
            self.client.set_payload(
                self.collection,
                payload=payload,
                points=models.PointIdsList(points=[str(c) for c in chunk_ids]),
                wait=True,
            )

    def point_payloads(self, document_id: uuid.UUID) -> dict[uuid.UUID, dict[str, object]]:
        """Every point of one document, id -> payload (paginated, no vectors)."""
        out: dict[uuid.UUID, dict[str, object]] = {}
        for record in self._scroll(_doc_filter(document_id), True):
            out[uuid.UUID(str(record.id))] = dict(record.payload or {})
        return out

    def point_ids(self, document_id: uuid.UUID) -> set[uuid.UUID]:
        """Ids of every point of one document (paginated, no payload, no vectors)."""
        return {uuid.UUID(str(r.id)) for r in self._scroll(_doc_filter(document_id), False)}

    def point_documents(self) -> dict[uuid.UUID, str | None]:
        """Every point in the collection, id -> its payload document_id (for orphan cleanup)."""
        out: dict[uuid.UUID, str | None] = {}
        for record in self._scroll(None, ["document_id"]):
            value = (record.payload or {}).get("document_id")
            out[uuid.UUID(str(record.id))] = str(value) if value is not None else None
        return out

    def _scroll(
        self, flt: models.Filter | None, with_payload: bool | list[str]
    ) -> Iterator[models.Record]:
        offset: models.ExtendedPointId | None = None
        while True:
            records, next_offset = self.client.scroll(
                self.collection,
                scroll_filter=flt,
                limit=_SCROLL_PAGE,
                offset=offset,
                with_payload=with_payload,
                with_vectors=False,
            )
            yield from records
            if next_offset is None:
                return
            offset = next_offset

    def count(self, document_id: uuid.UUID | None = None) -> int:
        flt = _doc_filter(document_id) if document_id else None
        return self.client.count(self.collection, count_filter=flt, exact=True).count

    def payloads(self, document_id: uuid.UUID) -> list[dict[str, object]]:
        return list(self.point_payloads(document_id).values())


def _doc_filter(document_id: uuid.UUID) -> models.Filter:
    return models.Filter(
        must=[
            models.FieldCondition(
                key="document_id", match=models.MatchValue(value=str(document_id))
            )
        ]
    )


@lru_cache
def get_chunk_index() -> ChunkIndex:
    settings = get_settings()
    return ChunkIndex(
        QdrantClient(url=settings.qdrant_url, timeout=60),
        settings.qdrant_collection,
        settings.embedding_dim,
    )
