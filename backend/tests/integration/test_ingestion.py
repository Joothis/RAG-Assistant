"""Ingestion against real PostgreSQL + Qdrant (fake embedder, real spreadsheet parsers)."""

from pathlib import Path

import duckdb
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from rag.db.models import Chunk, Document, IngestionEvent, SheetTable
from rag.index.qdrant_store import ChunkIndex
from rag.ingest.service import IngestionService
from tests.integration.conftest import entry, write_manifest

pytestmark = pytest.mark.integration


def statuses(report_outcomes: list) -> dict[str, str]:  # type: ignore[type-arg]
    return {o.source_path: o.status for o in report_outcomes}


def doc_by_path(session: Session, path: str) -> Document | None:
    session.expire_all()
    return session.scalar(select(Document).where(Document.source_path == path))


def chunk_ids(session: Session, doc: Document) -> set[str]:
    return {str(c) for c in session.scalars(select(Chunk.id).where(Chunk.document_id == doc.id))}


def point_ids(index: ChunkIndex, doc: Document) -> set[str]:
    return {str(p["chunk_id"]) for p in index.payloads(doc.id)}


def test_first_run_writes_every_store_and_rejects_untagged(
    service: IngestionService, mini_corpus: Path, db_session: Session, index: ChunkIndex
) -> None:
    report = service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")

    assert statuses(report.outcomes) == {
        "finance/spend.csv": "ingested",
        "hr/bands.xlsx": "ingested",
        "misc/untagged.csv": "rejected_no_acl",
    }
    spend = doc_by_path(db_session, "finance/spend.csv")
    bands = doc_by_path(db_session, "hr/bands.xlsx")
    assert spend is not None and bands is not None
    assert doc_by_path(db_session, "misc/untagged.csv") is None

    for doc, roles in ((spend, ["executive", "finance"]), (bands, ["hr"])):
        assert chunk_ids(db_session, doc) == point_ids(index, doc)
        for payload in index.payloads(doc.id):
            assert payload["allowed_roles"] == roles
            assert payload["status"] == "active"
    # 7 rows / 3 per chunk -> 3 chunks
    assert len(chunk_ids(db_session, spend)) == 3

    tables = db_session.scalars(select(SheetTable).where(SheetTable.document_id == bands.id)).all()
    assert sorted(t.sheet_name for t in tables) == ["Bands", "Notes"]
    bands_table = next(t for t in tables if t.sheet_name == "Bands")
    assert bands_table.table_name == "bands__bands"
    assert duckdb.connect().execute(
        f"SELECT count(*) FROM '{bands_table.parquet_path}'"
    ).fetchall() == [(4,)]

    # Every file has an event, including the rejected one.
    events = db_session.scalars(
        select(IngestionEvent).where(IngestionEvent.run_id == report.run_id)
    )
    assert {e.source_path for e in events} == set(statuses(report.outcomes))
    # The untagged file's content is nowhere in PostgreSQL.
    assert (
        db_session.scalar(select(func.count()).where(Chunk.text.contains("UNTAGGED-MARKER"))) == 0
    )


def test_rerun_is_a_no_op(
    service: IngestionService, mini_corpus: Path, db_session: Session, index: ChunkIndex
) -> None:
    service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")
    spend = doc_by_path(db_session, "finance/spend.csv")
    assert spend is not None
    before = chunk_ids(db_session, spend)
    count_before = index.count()

    report = service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")

    assert set(statuses(report.outcomes).values()) == {"unchanged", "rejected_no_acl"}
    assert chunk_ids(db_session, spend) == before
    assert index.count() == count_before
    spend_after = doc_by_path(db_session, "finance/spend.csv")
    assert spend_after is not None and spend_after.version == 1


def test_changed_file_replaces_content_in_every_store(
    service: IngestionService,
    mini_corpus: Path,
    db_session: Session,
    index: ChunkIndex,
    test_settings: object,
) -> None:
    service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")
    spend = doc_by_path(db_session, "finance/spend.csv")
    assert spend is not None
    old_chunks = chunk_ids(db_session, spend)
    old_parquet = db_session.scalar(
        select(SheetTable.parquet_path).where(SheetTable.document_id == spend.id)
    )
    assert old_parquet is not None

    (mini_corpus / "finance" / "spend.csv").write_text(
        "vendor,amount,paid\nNEW,1,no\n", encoding="utf-8"
    )
    report = service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")

    assert statuses(report.outcomes)["finance/spend.csv"] == "updated"
    spend = doc_by_path(db_session, "finance/spend.csv")
    assert spend is not None and spend.version == 2
    new_chunks = chunk_ids(db_session, spend)
    assert len(new_chunks) == 1 and not (new_chunks & old_chunks)
    assert point_ids(index, spend) == new_chunks
    assert not Path(old_parquet).exists()
    new_parquet = db_session.scalar(
        select(SheetTable.parquet_path).where(SheetTable.document_id == spend.id)
    )
    assert duckdb.connect().execute(f"SELECT vendor FROM '{new_parquet}'").fetchall() == [("NEW",)]


def test_acl_change_updates_postgres_and_qdrant_without_reparse(
    service: IngestionService, mini_corpus: Path, db_session: Session, index: ChunkIndex
) -> None:
    service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")
    bands = doc_by_path(db_session, "hr/bands.xlsx")
    assert bands is not None
    before = chunk_ids(db_session, bands)

    write_manifest(
        mini_corpus,
        [
            entry("finance/spend.csv", ["finance", "executive"], department="finance"),
            entry(
                "hr/bands.xlsx", ["hr", "executive"], department="hr", classification="restricted"
            ),
        ],
    )
    report = service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")

    assert statuses(report.outcomes)["hr/bands.xlsx"] == "acl_updated"
    bands = doc_by_path(db_session, "hr/bands.xlsx")
    assert bands is not None
    assert sorted(bands.allowed_roles) == ["executive", "hr"]
    assert chunk_ids(db_session, bands) == before  # not re-parsed
    assert {tuple(p["allowed_roles"]) for p in index.payloads(bands.id)} == {("executive", "hr")}  # type: ignore[arg-type]


def test_entry_with_empty_acl_is_rejected_and_stored_nowhere(
    service: IngestionService, mini_corpus: Path, db_session: Session, index: ChunkIndex
) -> None:
    write_manifest(mini_corpus, [entry("finance/spend.csv", [])])
    report = service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")
    assert statuses(report.outcomes)["finance/spend.csv"] == "rejected_invalid_acl"
    assert statuses(report.outcomes)["hr/bands.xlsx"] == "rejected_no_acl"
    assert db_session.scalar(select(func.count()).select_from(Document)) == 0
    assert index.count() == 0


def test_delete_removes_document_from_every_store(
    service: IngestionService, mini_corpus: Path, db_session: Session, index: ChunkIndex
) -> None:
    service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")
    bands = doc_by_path(db_session, "hr/bands.xlsx")
    assert bands is not None
    parquet_dir = Path(
        db_session.scalars(
            select(SheetTable.parquet_path).where(SheetTable.document_id == bands.id)
        ).first()  # type: ignore[arg-type]
    ).parent.parent

    bands_id = bands.id
    outcome = service.delete_document(bands_id)

    assert outcome is not None and outcome.status == "deleted"
    assert doc_by_path(db_session, "hr/bands.xlsx") is None
    assert db_session.scalar(select(func.count()).where(Chunk.document_id == bands_id)) == 0
    assert db_session.scalar(select(func.count()).where(SheetTable.document_id == bands_id)) == 0
    assert index.count(bands_id) == 0
    assert not parquet_dir.exists()


def test_prune_deletes_documents_dropped_from_manifest(
    service: IngestionService, mini_corpus: Path, db_session: Session, index: ChunkIndex
) -> None:
    service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")
    bands = doc_by_path(db_session, "hr/bands.xlsx")
    assert bands is not None
    bands_id = bands.id
    write_manifest(mini_corpus, [entry("finance/spend.csv", ["finance", "executive"])])

    report = service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml", prune=True)

    assert [o.status for o in report.outcomes if o.source_path == "hr/bands.xlsx"] == [
        "rejected_no_acl",
        "deleted",
    ]
    assert index.count(bands_id) == 0


def test_supersession_follows_the_newer_document(
    service: IngestionService, mini_corpus: Path, db_session: Session, index: ChunkIndex
) -> None:
    (mini_corpus / "finance" / "spend_v2.csv").write_text("vendor,amount\nX,5\n", encoding="utf-8")
    write_manifest(
        mini_corpus,
        [
            entry("finance/spend.csv", ["finance"]),
            entry("finance/spend_v2.csv", ["finance"], supersedes="finance/spend.csv"),
            entry("hr/bands.xlsx", ["hr"]),
        ],
    )
    service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")
    old = doc_by_path(db_session, "finance/spend.csv")
    new = doc_by_path(db_session, "finance/spend_v2.csv")
    assert old is not None and new is not None
    assert (old.status, new.status) == ("superseded", "active")
    assert {p["status"] for p in index.payloads(old.id)} == {"superseded"}

    service.delete_document(new.id)
    old = doc_by_path(db_session, "finance/spend.csv")
    assert old is not None and old.status == "active"
    assert {p["status"] for p in index.payloads(old.id)} == {"active"}


def test_missing_file_is_reported(service: IngestionService, mini_corpus: Path) -> None:
    write_manifest(
        mini_corpus,
        [entry("finance/spend.csv", ["finance"]), entry("finance/ghost.csv", ["finance"])],
    )
    report = service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")
    assert statuses(report.outcomes)["finance/ghost.csv"] == "missing_file"


def test_index_failure_rolls_back_and_keeps_previous_version(
    service: IngestionService,
    mini_corpus: Path,
    db_session: Session,
    index: ChunkIndex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")
    spend = doc_by_path(db_session, "finance/spend.csv")
    assert spend is not None
    before = chunk_ids(db_session, spend)
    (mini_corpus / "finance" / "spend.csv").write_text("vendor,amount\nZ,9\n", encoding="utf-8")

    def boom(_: object) -> None:
        raise RuntimeError("qdrant down")

    monkeypatch.setattr(index, "upsert", boom)
    report = service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")

    assert statuses(report.outcomes)["finance/spend.csv"] == "index_error"
    spend = doc_by_path(db_session, "finance/spend.csv")
    assert spend is not None and spend.version == 1
    assert chunk_ids(db_session, spend) == before == point_ids(index, spend)


def test_corrupt_spreadsheet_is_reported_not_dropped(
    service: IngestionService, mini_corpus: Path, db_session: Session
) -> None:
    (mini_corpus / "hr" / "bands.xlsx").write_bytes(b"not really a zip file")
    report = service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")
    outcome = next(o for o in report.outcomes if o.source_path == "hr/bands.xlsx")
    assert outcome.status == "parse_error"
    assert outcome.message
    assert statuses(report.outcomes)["finance/spend.csv"] == "ingested"
    assert db_session.execute(text("SELECT count(*) FROM documents")).scalar() == 1
