"""Ingestion failures must not leak document text into the API, ingestion_events or logs.

A SQLAlchemy error string normally embeds the bound parameters, i.e. the chunk text being
inserted. Here a parser yields a chunk whose cell_range is too long for its column, so the INSERT
fails with the secret text among the parameters.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
from qdrant_client import QdrantClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from rag.config import Settings
from rag.db.models import IngestionEvent
from rag.db.session import get_sessionmaker
from rag.index.qdrant_store import ChunkIndex
from rag.ingest import service as service_module
from rag.ingest.service import IngestionService
from rag.ingest.types import ParsedChunk, ParseResult
from rag.providers.embeddings import FakeEmbedder
from tests.integration.conftest import entry, write_manifest

pytestmark = [pytest.mark.integration, pytest.mark.security]

SECRET = "SECRET-CHUNK-TEXT-7f3a"


@pytest.fixture
def leak_index(settings: Settings) -> Iterator[ChunkIndex]:
    client = QdrantClient(url=settings.qdrant_url, timeout=30)
    if client.collection_exists(settings.qdrant_collection):
        client.delete_collection(settings.qdrant_collection)
    index = ChunkIndex(client, settings.qdrant_collection, settings.embedding_dim)
    index.ensure_collection()
    yield index
    client.close()


class RecordingLogger:
    """Stands in for the module logger, so the test sees exactly what is sent to logging
    regardless of how structlog was configured by earlier tests."""

    def __init__(self) -> None:
        self.records: list[tuple[str, str, dict[str, object]]] = []

    def __getattr__(self, level: str) -> object:
        def log(event: str, *args: object, **kw: object) -> None:
            self.records.append((level, event, {**kw, "args": args}))

        return log


def bad_parser(_: Path) -> ParseResult:
    return ParseResult(
        chunks=[
            ParsedChunk(
                text=f"Salary of the CFO: {SECRET}",
                chunk_type="sheet_rows",
                token_count=5,
                sheet_name="Pay",
                cell_range="A1:" + "Z" * 80,  # String(50) column: the INSERT fails
            )
        ]
    )


def test_insert_failure_does_not_leak_chunk_text(
    settings: Settings,
    db_session: Session,
    leak_index: ChunkIndex,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorder = RecordingLogger()
    monkeypatch.setattr(service_module, "log", recorder)
    root = tmp_path / "c"
    root.mkdir()
    (root / "pay.csv").write_text("x\n1\n", encoding="utf-8")
    write_manifest(root, [entry("pay.csv", ["executive"])])
    service = IngestionService(
        get_sessionmaker(),
        leak_index,
        FakeEmbedder(settings.embedding_dim),
        settings.model_copy(update={"data_dir": tmp_path / "data"}),
        parsers={".csv": bad_parser},
    )

    report = service.ingest_directory(root, root / "manifest.yaml")

    outcome = report.outcomes[0]
    assert outcome.status == "index_error"
    assert outcome.message is not None and SECRET not in outcome.message
    db_session.expire_all()
    messages = db_session.scalars(
        select(IngestionEvent.message).where(IngestionEvent.run_id == report.run_id)
    ).all()
    assert messages and all(SECRET not in (m or "") for m in messages)
    assert any(event == "index_error" for _, event, _ in recorder.records)  # it was logged
    assert SECRET not in repr(recorder.records)
    assert leak_index.count() == 0  # nothing left behind in Qdrant either
