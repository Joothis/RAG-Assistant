"""Cross-store consistency: Qdrant is never broader than PostgreSQL, failures converge on the next
run or on `reconcile`, one bad file never aborts a run, and the pipeline fingerprint is part of
the idempotency key."""

import uuid
from pathlib import Path

import pytest
from openpyxl import Workbook
from qdrant_client import models
from sqlalchemy import select
from sqlalchemy.orm import Session

from rag.access import qdrant_access_filter
from rag.auth.roles import Role
from rag.config import Settings
from rag.db.models import Chunk, Document, IngestionRun, SheetTable
from rag.db.session import get_sessionmaker
from rag.index.qdrant_store import PENDING, ChunkIndex, DocPayload, PointInput
from rag.ingest import service as service_module
from rag.ingest.service import IngestionBusyError, IngestionService, RunReport
from rag.providers.embeddings import FakeEmbedder
from tests.integration.conftest import entry, sheet_parsers, write_manifest

pytestmark = pytest.mark.integration


def statuses(report: RunReport) -> dict[str, str]:
    return {o.source_path: o.status for o in report.outcomes}


def doc_by_path(session: Session, path: str) -> Document:
    session.expire_all()
    doc = session.scalar(select(Document).where(Document.source_path == path))
    assert doc is not None
    return doc


def roles_in_qdrant(index: ChunkIndex, doc_id: uuid.UUID) -> set[tuple[str, ...]]:
    return {tuple(p["allowed_roles"]) for p in index.payloads(doc_id)}  # type: ignore[arg-type]


def chunk_ids(session: Session, doc_id: uuid.UUID) -> set[uuid.UUID]:
    return set(session.scalars(select(Chunk.id).where(Chunk.document_id == doc_id)))


def visible_to(index: ChunkIndex, roles: list[Role], doc_id: uuid.UUID) -> int:
    flt = models.Filter(
        must=[
            qdrant_access_filter(roles),
            models.FieldCondition(key="document_id", match=models.MatchValue(value=str(doc_id))),
        ]
    )
    return index.client.count(index.collection, count_filter=flt, exact=True).count


def manifest_with_spend_roles(root: Path, roles: list[str]) -> None:
    write_manifest(
        root,
        [
            entry("finance/spend.csv", roles, department="finance"),
            entry("hr/bands.xlsx", ["hr"], department="hr", classification="restricted"),
        ],
    )


class Flaky:
    """Wraps an index method: fails on the listed call numbers (1-based), passes otherwise."""

    def __init__(self, real: object, fail_on: set[int]) -> None:
        self.real = real
        self.fail_on = fail_on
        self.calls = 0

    def __call__(self, *args: object, **kwargs: object) -> object:
        self.calls += 1
        if self.calls in self.fail_on:
            raise RuntimeError("qdrant unavailable")
        return self.real(*args, **kwargs)  # type: ignore[operator]


def test_failed_acl_narrowing_keeps_old_acl_and_converges(
    service: IngestionService,
    mini_corpus: Path,
    db_session: Session,
    index: ChunkIndex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")
    spend_id = doc_by_path(db_session, "finance/spend.csv").id

    manifest_with_spend_roles(mini_corpus, ["finance"])  # narrowing: executive loses access
    monkeypatch.setattr(index, "set_state", Flaky(index.set_state, {1}))
    report = service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")

    assert statuses(report)["finance/spend.csv"] == "index_error"
    # Nothing committed: PostgreSQL still has the old ACL, Qdrant is not broader than it.
    assert sorted(doc_by_path(db_session, "finance/spend.csv").allowed_roles) == [
        "executive",
        "finance",
    ]
    assert roles_in_qdrant(index, spend_id) <= {("executive", "finance")}
    monkeypatch.undo()

    report = service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")
    assert statuses(report)["finance/spend.csv"] == "acl_updated"
    assert sorted(doc_by_path(db_session, "finance/spend.csv").allowed_roles) == ["finance"]
    assert roles_in_qdrant(index, spend_id) == {("finance",)}
    assert visible_to(index, [Role.EXECUTIVE], spend_id) == 0


def test_failed_acl_widening_stays_narrow_then_repairs(
    service: IngestionService,
    mini_corpus: Path,
    db_session: Session,
    index: ChunkIndex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest_with_spend_roles(mini_corpus, ["finance"])
    service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")
    spend_id = doc_by_path(db_session, "finance/spend.csv").id

    manifest_with_spend_roles(mini_corpus, ["finance", "executive"])  # widening
    monkeypatch.setattr(index, "set_state", Flaky(index.set_state, {1}))
    report = service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")

    # PostgreSQL committed the wider ACL; Qdrant stayed narrower (a miss, never a leak).
    assert statuses(report)["finance/spend.csv"] == "sync_pending"
    assert sorted(doc_by_path(db_session, "finance/spend.csv").allowed_roles) == [
        "executive",
        "finance",
    ]
    assert roles_in_qdrant(index, spend_id) == {("finance",)}
    monkeypatch.undo()

    # Same bytes and manifest: the unchanged path verifies Qdrant and repairs it.
    report = service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")
    assert statuses(report)["finance/spend.csv"] == "repaired"
    assert roles_in_qdrant(index, spend_id) == {("executive", "finance")}


def test_failed_switch_on_after_content_update_leaves_points_pending(
    service: IngestionService,
    mini_corpus: Path,
    db_session: Session,
    index: ChunkIndex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")
    spend_id = doc_by_path(db_session, "finance/spend.csv").id
    (mini_corpus / "finance" / "spend.csv").write_text("vendor,amount\nNEW,1\n", encoding="utf-8")

    monkeypatch.setattr(index, "set_state", Flaky(index.set_state, {1}))
    report = service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")
    assert statuses(report)["finance/spend.csv"] == "sync_pending"
    assert {p["status"] for p in index.payloads(spend_id)} == {"pending"}
    assert visible_to(index, [Role.FINANCE], spend_id) == 0
    monkeypatch.undo()

    report = service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")
    assert statuses(report)["finance/spend.csv"] == "repaired"
    assert {p["status"] for p in index.payloads(spend_id)} == {"active"}
    assert visible_to(index, [Role.FINANCE], spend_id) == 1


@pytest.mark.security
def test_tampered_qdrant_payload_is_repaired_and_never_leaks(
    service: IngestionService, mini_corpus: Path, db_session: Session, index: ChunkIndex
) -> None:
    service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")
    bands_id = doc_by_path(db_session, "hr/bands.xlsx").id
    assert visible_to(index, [Role.EMPLOYEE], bands_id) == 0

    index.set_state(
        bands_id, DocPayload(("employee", "hr"), "active", "hr", "restricted")
    )  # simulated drift / tampering
    assert visible_to(index, [Role.EMPLOYEE], bands_id) > 0

    report = service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")
    assert statuses(report)["hr/bands.xlsx"] == "repaired"
    assert visible_to(index, [Role.EMPLOYEE], bands_id) == 0
    assert roles_in_qdrant(index, bands_id) == {("hr",)}


def test_missing_and_stray_points_are_repaired_on_rerun(
    service: IngestionService, mini_corpus: Path, db_session: Session, index: ChunkIndex
) -> None:
    service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")
    spend_id = doc_by_path(db_session, "finance/spend.csv").id
    expected = chunk_ids(db_session, spend_id)
    index.delete_points([next(iter(expected))])

    report = service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")

    outcome = next(o for o in report.outcomes if o.source_path == "finance/spend.csv")
    assert outcome.status == "repaired" and outcome.message is not None
    assert "rebuilt 1 missing point" in outcome.message
    assert set(index.point_payloads(spend_id)) == expected


def test_reconcile_rewrites_payloads_and_deletes_orphans(
    service: IngestionService,
    mini_corpus: Path,
    db_session: Session,
    index: ChunkIndex,
    test_settings: Settings,
) -> None:
    service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")
    bands_id = doc_by_path(db_session, "hr/bands.xlsx").id
    index.set_state(bands_id, DocPayload(("employee",), "active", "hr", "restricted"))
    ghost_doc = uuid.uuid4()
    index.client.upsert(
        index.collection,
        points=[
            models.PointStruct(
                id=str(uuid.uuid4()),
                vector={"dense": [0.1] * test_settings.embedding_dim},
                payload={"document_id": str(ghost_doc), "allowed_roles": ["employee"]},
            )
        ],
        wait=True,
    )
    orphan_dir = test_settings.data_dir / "sheets" / str(ghost_doc) / "v1"
    orphan_dir.mkdir(parents=True)
    (orphan_dir / "t.parquet").write_bytes(b"x")

    report = service.reconcile()

    by_path = statuses(report)
    assert by_path["hr/bands.xlsx"] == "reconciled"
    assert by_path["finance/spend.csv"] == "in_sync"
    assert by_path["<orphan points>"] == "orphans_deleted"
    assert by_path["<orphan files>"] == "orphans_deleted"
    assert roles_in_qdrant(index, bands_id) == {("hr",)}
    assert index.count(ghost_doc) == 0
    assert not orphan_dir.parent.exists()
    # Parquet of real documents is untouched.
    for path in db_session.scalars(select(SheetTable.parquet_path)):
        assert Path(path).exists()

    again = service.reconcile()
    assert set(statuses(again).values()) == {"in_sync"}


def test_one_failing_file_does_not_abort_the_run(
    service: IngestionService,
    mini_corpus: Path,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = service_module.sha256_file

    def flaky_hash(path: Path) -> str:
        if path.name == "bands.xlsx":
            raise OSError("disk read error with secret detail")
        return real(path)

    monkeypatch.setattr(service_module, "sha256_file", flaky_hash)
    report = service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")

    outcome = next(o for o in report.outcomes if o.source_path == "hr/bands.xlsx")
    assert outcome.status == "index_error"
    assert outcome.message == "ingestion failed (OSError)"  # class only, never exception text
    assert statuses(report)["finance/spend.csv"] == "ingested"
    db_session.expire_all()
    run = db_session.get(IngestionRun, report.run_id)
    assert run is not None and run.finished_at is not None


def test_missing_file_is_pruned_only_with_prune(
    service: IngestionService, mini_corpus: Path, db_session: Session, index: ChunkIndex
) -> None:
    service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")
    spend_id = doc_by_path(db_session, "finance/spend.csv").id
    (mini_corpus / "finance" / "spend.csv").unlink()

    report = service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")
    assert statuses(report)["finance/spend.csv"] == "missing_file"
    assert index.count(spend_id) > 0  # reported (exit code 1), not silently deleted

    report = service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml", prune=True)
    assert [o.status for o in report.outcomes if o.source_path == "finance/spend.csv"] == [
        "missing_file",
        "deleted",
    ]
    db_session.expire_all()
    assert db_session.get(Document, spend_id) is None
    assert index.count(spend_id) == 0


def test_sheets_with_colliding_identifiers_get_unique_tables(
    service: IngestionService, tmp_path: Path, db_session: Session
) -> None:
    root = tmp_path / "c"
    root.mkdir()
    wb = Workbook()
    first = wb.active
    assert first is not None
    first.title = "Q1 Sales"
    first.append(["region", "amount"])
    first.append(["North", 1])
    second = wb.create_sheet("Q1-Sales")
    second.append(["region", "amount"])
    second.append(["South", 2])
    wb.save(root / "sales.xlsx")
    write_manifest(root, [entry("sales.xlsx", ["finance"])])

    report = service.ingest_directory(root, root / "manifest.yaml")

    assert statuses(report)["sales.xlsx"] == "ingested"
    names = sorted(db_session.scalars(select(SheetTable.table_name)))
    assert names == ["sales__q1_sales", "sales__q1_sales_2"]


def test_pipeline_settings_change_reingests_and_force_reparses(
    service: IngestionService,
    mini_corpus: Path,
    db_session: Session,
    index: ChunkIndex,
    test_settings: Settings,
) -> None:
    service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")
    spend = doc_by_path(db_session, "finance/spend.csv")
    assert len(chunk_ids(db_session, spend.id)) == 3  # 7 rows, 3 per chunk

    report = service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml", force=True)
    assert statuses(report)["finance/spend.csv"] == "updated"
    assert doc_by_path(db_session, "finance/spend.csv").version == 2

    # Same bytes, different chunking settings: the fingerprint changes, so it is re-ingested.
    retuned = IngestionService(
        get_sessionmaker(),
        index,
        FakeEmbedder(test_settings.embedding_dim),
        test_settings.model_copy(update={"sheet_rows_per_chunk": 7}),
        parsers=sheet_parsers(),
    )
    report = retuned.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")
    assert statuses(report)["finance/spend.csv"] == "updated"
    assert doc_by_path(db_session, "finance/spend.csv").version == 3
    report = retuned.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")
    assert statuses(report)["finance/spend.csv"] == "unchanged"


def test_ingestion_lock_is_exclusive(service: IngestionService) -> None:
    with service.exclusive(None), pytest.raises(IngestionBusyError), service.exclusive(0.3):
        pass
    with service.exclusive(0):  # released again
        pass


def test_failed_delete_in_qdrant_keeps_the_document(
    service: IngestionService,
    mini_corpus: Path,
    db_session: Session,
    index: ChunkIndex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")
    bands_id = doc_by_path(db_session, "hr/bands.xlsx").id
    monkeypatch.setattr(index, "delete_document", Flaky(index.delete_document, {1}))

    outcome = service.delete_document(bands_id)

    assert outcome is not None and outcome.status == "index_error"
    db_session.expire_all()
    assert db_session.get(Document, bands_id) is not None
    monkeypatch.undo()
    outcome = service.delete_document(bands_id)
    assert outcome is not None and outcome.status == "deleted"
    assert index.count(bands_id) == 0


@pytest.mark.security
def test_stray_pending_point_is_deleted_before_a_content_update_switches_points_on(
    service: IngestionService,
    mini_corpus: Path,
    db_session: Session,
    index: ChunkIndex,
    test_settings: Settings,
) -> None:
    service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")
    spend_id = doc_by_path(db_session, "finance/spend.csv").id
    stray = uuid.uuid4()  # e.g. left by a process killed between upsert and commit
    index.upsert(
        [
            PointInput(
                chunk_id=stray,
                document_id=spend_id,
                text="stray",
                dense=FakeEmbedder(test_settings.embedding_dim).embed_documents(["stray"])[0],
                allowed_roles=["finance"],
                status=PENDING,
                department="finance",
                classification="confidential",
                injection_flag=False,
            )
        ]
    )
    (mini_corpus / "finance" / "spend.csv").write_text("vendor,amount\nNEW,1\n", encoding="utf-8")

    report = service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")

    assert statuses(report)["finance/spend.csv"] == "updated"
    db_session.expire_all()
    expected = chunk_ids(db_session, spend_id)
    assert stray not in expected
    assert set(index.point_payloads(spend_id)) == expected
    assert {p["status"] for p in index.payloads(spend_id)} == {"active"}
