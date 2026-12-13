"""Ingestion: manifest + files -> PostgreSQL (source of truth), Qdrant (vectors), Parquet (sheets).

Guarantees:
- No ACL, no ingestion: files without a valid manifest entry are rejected and written nowhere.
- Idempotent by an ingest key = SHA-256 of the file bytes plus a fingerprint of the pipeline
  settings (parser version, chunking, tokenizer, embedding model), stored in
  `documents.content_hash`. An unchanged file with unchanged settings is not re-parsed; its
  metadata/ACL is applied and its Qdrant points are verified against PostgreSQL and repaired.
- Every file gets an event (status + message); nothing is dropped silently. One failing file never
  aborts the run. Messages carry reason codes and exception class names, never exception text
  (which can quote document content).
- Qdrant is never broader than PostgreSQL (ADR 0010): new points are written with status
  `pending` and switched on only after the PostgreSQL commit; an ACL/status change first narrows
  Qdrant to the intersection of old and new, then commits, then widens. A failure leaves Qdrant
  narrower (a miss, never a leak) and the next run or `rag-ingest reconcile` converges it.
- One ingestion operation at a time per database (PostgreSQL advisory lock), so concurrent CLI
  runs and API uploads cannot race on versions, table names or files.
"""

import hashlib
import shutil
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import lru_cache
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Literal

import yaml
from pydantic import ValidationError
from sqlalchemy import Engine, delete, exists, select, text
from sqlalchemy.orm import Session, sessionmaker

from rag.auth.roles import Role
from rag.config import Settings
from rag.db.models import Chunk, Document, DocumentAcl, IngestionEvent, IngestionRun, SheetTable
from rag.index.qdrant_store import PENDING, ChunkIndex, DocPayload, PointInput
from rag.ingest.injection import looks_like_injection
from rag.ingest.manifest import ManifestEntry
from rag.ingest.parquet import write_sheet_parquet
from rag.ingest.sheets import parse_csv, parse_xlsx, sanitise_identifier
from rag.ingest.types import (
    ParseError,
    ParseResult,
    clamp_section_path,
    clamp_sheet_name,
)
from rag.log import get_logger
from rag.providers.embeddings import Embedder

log = get_logger(__name__)

SUPPORTED = {".pdf", ".xlsx", ".csv"}
UPLOAD_PREFIX = "uploads/"
STAGING_DIR = ".staging"  # under <data_dir>/uploads/; upload bytes wait here until ingested

# Bump when parsing/chunking code changes in a way that should re-ingest existing documents.
INGEST_VERSION = "2"
# Arbitrary constant key for pg_advisory_lock: one ingestion operation per database at a time.
LOCK_KEY = 0x52414749  # "RAGI"
API_LOCK_WAIT_S = 10.0

OK_STATUSES = frozenset(
    {
        "ingested",
        "ingested_with_warnings",
        "updated",
        "updated_with_warnings",
        "unchanged",
        "repaired",
        "acl_updated",
        "metadata_updated",
        "sync_pending",  # PostgreSQL committed; Qdrant is narrower until the next run/reconcile
    }
)
SYNC_PENDING_MSG = "Qdrant payload not updated yet (access is narrower); run rag-ingest reconcile"

Parser = Callable[[Path], ParseResult]
# Seconds to wait for the ingestion lock; None waits indefinitely; "api" uses the service's
# api_lock_wait_s (short, so HTTP requests fail fast with 503 instead of hanging).
LockWait = float | None | Literal["api"]


class IngestionBusyError(Exception):
    """Another ingestion operation holds the lock."""


class ManifestManagedError(Exception):
    """The document's ACL comes from the manifest; change it there, not through the API."""


class DocumentExistsError(Exception):
    """An upload would replace an existing document and replace=False."""


@dataclass(frozen=True)
class FileOutcome:
    source_path: str
    status: str
    message: str | None = None
    document_id: uuid.UUID | None = None
    chunk_count: int | None = None
    duration_ms: int | None = None


@dataclass
class RunReport:
    run_id: uuid.UUID
    outcomes: list[FileOutcome] = field(default_factory=list)

    @property
    def counts(self) -> dict[str, int]:
        return dict(Counter(o.status for o in self.outcomes))


def load_manifest_entries(path: Path) -> tuple[dict[str, ManifestEntry], dict[str, str]]:
    """Validate entries one by one, so one bad entry rejects one file, not the whole run."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    valid: dict[str, ManifestEntry] = {}
    errors: dict[str, str] = {}
    for index, item in enumerate(raw.get("documents") or []):
        key = (
            str(item.get("path", f"<entry {index}>"))
            if isinstance(item, dict)
            else f"<entry {index}>"
        )
        key = key.replace("\\", "/").lstrip("/")
        try:
            entry = ManifestEntry.model_validate(item)
        except ValidationError as exc:
            errors[key] = "; ".join(
                f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()
            )
            continue
        if entry.path in valid:
            errors[entry.path] = "duplicate manifest entry"
            valid.pop(entry.path)
            continue
        valid[entry.path] = entry
    return valid, errors


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


@lru_cache
def _package_version(name: str) -> str:
    try:
        return version(name)
    except PackageNotFoundError:
        return "none"


def pipeline_fingerprint(settings: Settings, suffix: str) -> str:
    """Everything besides the file bytes that determines the stored chunks and vectors."""
    parts = [
        f"ingest={INGEST_VERSION}",
        f"embed={settings.embedding_provider}:{settings.embedding_model}:{settings.embedding_dim}",
        f"tokenizer={settings.chunk_tokenizer}",
    ]
    if suffix == ".pdf":
        parts += [
            f"docling={_package_version('docling')}",
            f"docling_core={_package_version('docling-core')}",
            f"max_tokens={settings.chunk_max_tokens}",
        ]
    else:
        parts.append(f"rows_per_chunk={settings.sheet_rows_per_chunk}")
    return ";".join(parts)


def ingest_key(file_sha256: str, fingerprint: str) -> str:
    """Stored in documents.content_hash (64 hex chars, no schema change)."""
    return hashlib.sha256(f"{file_sha256}\n{fingerprint}".encode()).hexdigest()


def _error(reason: str, exc: BaseException) -> str:
    """Reason code plus exception class. Never the exception text: SQL errors and parser errors
    can quote document content (ADR 0003)."""
    return f"{reason} ({exc.__class__.__name__})"


def _state(doc: Document) -> DocPayload:
    return DocPayload(
        tuple(sorted(r.value for r in doc.allowed_roles)),
        doc.status,
        doc.department,
        doc.classification,
    )


class IngestionService:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        index: ChunkIndex,
        embedder: Embedder,
        settings: Settings,
        parsers: dict[str, Parser] | None = None,
    ) -> None:
        self.sessions = sessions
        self.index = index
        self.embedder = embedder
        self.settings = settings
        self.parsers = parsers or default_parsers(settings)
        self.api_lock_wait_s = API_LOCK_WAIT_S

    # ------------------------------------------------------------------ lock
    @contextmanager
    def exclusive(self, wait_s: LockWait) -> Iterator[None]:
        """Hold a session-level PostgreSQL advisory lock on a dedicated connection.

        wait_s=None waits indefinitely; otherwise raises IngestionBusyError after wait_s seconds
        ("api": self.api_lock_wait_s).
        Not re-entrant: only public entry points take it.
        """
        with self.sessions() as session:
            bind = session.get_bind()
        engine = bind if isinstance(bind, Engine) else bind.engine
        conn = engine.connect()
        try:
            if wait_s == "api":
                wait_s = self.api_lock_wait_s
            deadline = None if wait_s is None else time.monotonic() + wait_s
            while not conn.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK_KEY}):
                conn.commit()
                if deadline is not None and time.monotonic() >= deadline:
                    raise IngestionBusyError
                time.sleep(0.25)
            conn.commit()  # the lock is session-level; do not sit idle in a transaction
            try:
                yield
            finally:
                conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": LOCK_KEY})
                conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------------ runs
    def start_run(self, source: str, triggered_by: uuid.UUID | None = None) -> uuid.UUID:
        with self.sessions() as session:
            run = IngestionRun(source=source, triggered_by=triggered_by)
            session.add(run)
            session.commit()
            return run.id

    def finish_run(self, run_id: uuid.UUID) -> None:
        try:
            with self.sessions() as session:
                run = session.get(IngestionRun, run_id)
                if run is not None:
                    run.finished_at = datetime.now(UTC)
                    session.commit()
        except Exception as exc:
            log.error("finish_run_failed", run_id=str(run_id), error_type=type(exc).__name__)

    def _record(self, run_id: uuid.UUID, outcome: FileOutcome) -> FileOutcome:
        try:
            with self.sessions() as session:
                session.add(
                    IngestionEvent(
                        run_id=run_id,
                        source_path=outcome.source_path,
                        document_id=outcome.document_id,
                        status=outcome.status,
                        message=outcome.message,
                        chunk_count=outcome.chunk_count,
                        duration_ms=outcome.duration_ms,
                    )
                )
                session.commit()
        except Exception as exc:  # the outcome is still returned and reported to the caller
            log.error(
                "ingest_event_not_recorded",
                run_id=str(run_id),
                source_path=outcome.source_path,
                error_type=type(exc).__name__,
            )
        log.info(
            "ingest_file",
            run_id=str(run_id),
            source_path=outcome.source_path,
            document_id=str(outcome.document_id) if outcome.document_id else None,
            status=outcome.status,
            chunks=outcome.chunk_count,
            duration_ms=outcome.duration_ms,
        )
        return outcome

    # ------------------------------------------------------------- directory
    def ingest_directory(
        self,
        root: Path,
        manifest_path: Path,
        *,
        prune: bool = False,
        force: bool = False,
        source: str = "cli",
        wait_s: float | None = None,
    ) -> RunReport:
        """Ingest every supported file under `root` that has a manifest entry.

        The manifest is the source of truth for the documents it manages: their ACL and
        metadata are re-applied on every run (API ACL edits are only allowed for uploads).
        With `prune`, stored manifest-managed documents that are no longer in the manifest, or
        whose file is gone, are deleted from every store. `force` re-parses and re-embeds even
        unchanged files.
        """
        with self.exclusive(wait_s):
            self.index.ensure_collection()
            run_id = self.start_run(source)
            report = RunReport(run_id)
            try:
                entries, errors = load_manifest_entries(manifest_path)
                on_disk = {
                    p.relative_to(root).as_posix()
                    for p in root.rglob("*")
                    if p.is_file() and p.suffix.lower() in SUPPORTED
                }
                for rel in sorted(on_disk | set(entries) | set(errors)):
                    if rel in errors:
                        outcome = FileOutcome(rel, "rejected_invalid_acl", errors[rel])
                    elif rel not in entries:
                        outcome = FileOutcome(rel, "rejected_no_acl", "file has no manifest entry")
                    elif rel not in on_disk:
                        outcome = FileOutcome(rel, "missing_file", "manifest entry has no file")
                    else:
                        outcome = self._ingest_one(entries[rel], root / rel, force=force)
                    report.outcomes.append(self._record(run_id, outcome))

                if prune:
                    keep = {p for p in entries if p in on_disk}
                    for outcome in self._prune(keep):
                        report.outcomes.append(self._record(run_id, outcome))
                for outcome in self.refresh_supersession():
                    report.outcomes.append(self._record(run_id, outcome))
            finally:
                self.finish_run(run_id)
            return report

    def ingest_upload(
        self,
        staged: Path,
        entry: ManifestEntry,
        triggered_by: uuid.UUID,
        *,
        replace: bool = False,
        wait_s: LockWait = "api",
    ) -> FileOutcome:
        """Ingest an uploaded file from its staging path. The file is moved to
        <data_dir>/<entry.path> only if ingestion succeeded; the staged copy is always removed.
        Raises DocumentExistsError if the path is taken and replace is False."""
        try:
            with self.exclusive(wait_s):
                with self.sessions() as session:
                    taken = session.scalar(
                        select(exists().where(Document.source_path == entry.path))
                    )
                if taken and not replace:
                    raise DocumentExistsError(entry.path)
                self.index.ensure_collection()
                run_id = self.start_run("api", triggered_by)
                try:
                    outcome = self._ingest_one(entry, staged)
                    if outcome.status in OK_STATUSES:
                        target = self.settings.data_dir / entry.path
                        target.parent.mkdir(parents=True, exist_ok=True)
                        staged.replace(target)
                    outcome = self._record(run_id, outcome)
                    for extra in self.refresh_supersession():
                        self._record(run_id, extra)
                finally:
                    self.finish_run(run_id)
                return outcome
        finally:
            staged.unlink(missing_ok=True)

    # ------------------------------------------------------------- one file
    def _ingest_one(self, entry: ManifestEntry, path: Path, *, force: bool = False) -> FileOutcome:
        """Never raises: every failure becomes an outcome."""
        started = time.perf_counter()
        try:
            return self._ingest_one_unsafe(entry, path, force, started)
        except Exception as exc:
            log.error("ingest_failed", source_path=entry.path, error_type=type(exc).__name__)
            return FileOutcome(
                entry.path, "index_error", _error("ingestion failed", exc), None, None, _ms(started)
            )

    def _ingest_one_unsafe(
        self, entry: ManifestEntry, path: Path, force: bool, started: float
    ) -> FileOutcome:
        suffix = Path(entry.path).suffix.lower()
        if suffix not in SUPPORTED:
            return FileOutcome(entry.path, "unsupported_type", f"unsupported file type {suffix}")
        key = ingest_key(sha256_file(path), pipeline_fingerprint(self.settings, suffix))

        with self.sessions() as session:
            existing = session.scalar(select(Document).where(Document.source_path == entry.path))
            if existing is not None and existing.content_hash == key and not force:
                status, message = self._refresh_unchanged(session, existing, entry)
                return FileOutcome(entry.path, status, message, existing.id, None, _ms(started))

        try:
            parsed = self.parsers[suffix](path)
        except ParseError as exc:  # our own messages: no document text
            return FileOutcome(entry.path, "parse_error", str(exc), None, None, _ms(started))
        except Exception as exc:  # unexpected parser crash: report, never drop silently
            log.error("parser_crash", source_path=entry.path, error_type=type(exc).__name__)
            return FileOutcome(
                entry.path, "parse_error", _error("parser crashed", exc), None, None, _ms(started)
            )

        try:
            doc_id, n_chunks, notes = self._replace_document(entry, key, suffix, parsed)
        except Exception as exc:
            log.error("index_error", source_path=entry.path, error_type=type(exc).__name__)
            return FileOutcome(
                entry.path,
                "index_error",
                _error("index update failed", exc),
                None,
                None,
                _ms(started),
            )
        status = "ingested" if existing is None else "updated"
        messages = list(parsed.warnings)
        if parsed.warnings:
            status = f"{status}_with_warnings"
        if "sync_pending" in notes:
            status = "sync_pending"
            messages.insert(0, SYNC_PENDING_MSG)
        if "cleanup_pending" in notes:
            messages.append("old Qdrant points not removed yet; run rag-ingest reconcile")
        return FileOutcome(
            entry.path, status, "; ".join(messages) or None, doc_id, n_chunks, _ms(started)
        )

    def _refresh_unchanged(
        self, session: Session, doc: Document, entry: ManifestEntry
    ) -> tuple[str, str | None]:
        """Same bytes and settings: verify/repair Qdrant against PostgreSQL, then apply any
        manifest metadata/ACL change."""
        repairs = self._verify_points(session, doc)
        status = self._apply_metadata(session, doc, entry)
        if status == "sync_pending":
            return status, SYNC_PENDING_MSG
        if repairs and status == "unchanged":
            return "repaired", "; ".join(repairs)
        return status, "; ".join(repairs) or None

    def _apply_metadata(self, session: Session, doc: Document, entry: ManifestEntry) -> str:
        roles_changed = doc.allowed_roles != entry.allowed_roles
        meta_changed = (
            doc.title != entry.title
            or doc.department != entry.department
            or doc.classification != entry.classification
            or doc.effective_date != entry.effective_date
            or doc.supersedes_path != entry.supersedes
        )
        if not roles_changed and not meta_changed:
            return "unchanged"
        old = _state(doc)
        doc.title = entry.title
        doc.department = entry.department
        doc.classification = entry.classification
        doc.effective_date = entry.effective_date
        doc.supersedes_path = entry.supersedes
        if roles_changed:
            doc.acl_rows = [DocumentAcl(role=r) for r in sorted(entry.allowed_roles)]
        synced = self._transition(session, doc.id, old, _state(doc))
        if not synced:
            return "sync_pending"
        return "acl_updated" if roles_changed else "metadata_updated"

    def _transition(
        self, session: Session, doc_id: uuid.UUID, old: DocPayload, new: DocPayload
    ) -> bool:
        """Commit `session` (which changes a document from `old` to `new`) so that Qdrant is never
        broader than PostgreSQL: narrow Qdrant to old∩new, commit, then widen to `new`.

        Raises (after rolling back) if narrowing or the commit fails; Qdrant is then at most
        narrower than PostgreSQL. Returns False if only the final widening failed.
        """
        interim = old.narrowest(new)
        try:
            if interim != old:
                self.index.set_state(doc_id, interim)
            session.commit()
        except Exception:
            session.rollback()
            raise
        if interim != new:
            try:
                self.index.set_state(doc_id, new)
            except Exception as exc:
                log.error(
                    "payload_sync_pending", document_id=str(doc_id), error_type=type(exc).__name__
                )
                return False
        return True

    def _replace_document(
        self, entry: ManifestEntry, key: str, suffix: str, parsed: ParseResult
    ) -> tuple[uuid.UUID, int, set[str]]:
        texts = [c.text for c in parsed.chunks]
        vectors = self.embedder.embed_documents(texts)
        notes: set[str] = set()

        with self.sessions() as session:
            doc = session.scalar(select(Document).where(Document.source_path == entry.path))
            old_state = _state(doc) if doc is not None else None
            superseded = session.scalar(
                select(
                    exists().where(
                        Document.supersedes_path == entry.path,
                        Document.source_path != entry.path,
                    )
                )
            )
            if doc is None:
                doc = Document(source_path=entry.path, version=0, status="active")
                session.add(doc)
            doc.status = "superseded" if superseded else "active"
            doc.title = entry.title
            doc.department = entry.department
            doc.classification = entry.classification
            doc.file_type = suffix.lstrip(".")
            doc.content_hash = key
            doc.version = (doc.version or 0) + 1
            doc.effective_date = entry.effective_date
            doc.supersedes_path = entry.supersedes
            doc.page_count = parsed.page_count
            doc.acl_rows = [DocumentAcl(role=r) for r in sorted(entry.allowed_roles)]
            session.flush()  # assigns doc.id
            doc_id = doc.id
            new_state = _state(doc)

            old_chunk_ids = list(
                session.scalars(select(Chunk.id).where(Chunk.document_id == doc_id))
            )
            old_sheet_dirs = [
                Path(p).parent
                for p in session.scalars(
                    select(SheetTable.parquet_path).where(SheetTable.document_id == doc_id)
                )
            ]
            session.execute(delete(Chunk).where(Chunk.document_id == doc_id))
            session.execute(delete(SheetTable).where(SheetTable.document_id == doc_id))

            new_chunks = [
                Chunk(
                    id=uuid.uuid4(),
                    document_id=doc_id,
                    ordinal=i,
                    chunk_type=c.chunk_type,
                    text=c.text,
                    page_start=c.page_start,
                    page_end=c.page_end,
                    section_path=(clamp_section_path([c.section_path]) if c.section_path else None),
                    sheet_name=clamp_sheet_name(c.sheet_name) if c.sheet_name else None,
                    cell_range=c.cell_range,
                    token_count=c.token_count,
                    injection_flag=looks_like_injection(c.text),
                )
                for i, c in enumerate(parsed.chunks)
            ]
            session.add_all(new_chunks)

            sheet_dir = self.settings.data_dir / "sheets" / str(doc_id) / f"v{doc.version}"
            # New points are invisible to the access filter (status pending) until commit.
            new_points = [
                PointInput(
                    chunk_id=ch.id,
                    document_id=doc_id,
                    text=ch.text,
                    dense=vec,
                    allowed_roles=list(new_state.allowed_roles),
                    status=PENDING,
                    department=new_state.department,
                    classification=new_state.classification,
                    injection_flag=ch.injection_flag,
                )
                for ch, vec in zip(new_chunks, vectors, strict=True)
            ]
            interim = old_state.narrowest(new_state) if old_state is not None else None
            try:
                used_names: set[str] = set()
                for sheet in parsed.sheets:
                    table_name = self._table_name(
                        session, doc_id, entry.path, sheet.sheet_name, used_names
                    )
                    used_names.add(table_name)
                    target = sheet_dir / f"{table_name}.parquet"
                    write_sheet_parquet(sheet, target)
                    session.add(
                        SheetTable(
                            document_id=doc_id,
                            sheet_name=clamp_sheet_name(sheet.sheet_name),
                            table_name=table_name,
                            parquet_path=str(target),
                            columns=[
                                {"name": c.name, "source_name": c.source_name, "type": c.sql_type}
                                for c in sheet.columns
                            ],
                            row_count=len(sheet.rows),
                            cell_range=sheet.cell_range,
                        )
                    )
                    session.flush()
                # Points of this document that PostgreSQL does not know (left by a process killed
                # between upsert and commit, or by a failed cleanup) would be switched on by the
                # document-wide set_state below: delete them before anything is widened.
                known = set(old_chunk_ids)
                strays = [pid for pid in self.index.point_ids(doc_id) if pid not in known]
                if strays:
                    self.index.delete_points(strays)
                    log.warning("stray_points_deleted", document_id=str(doc_id), count=len(strays))
                self.index.upsert(new_points)
                if old_state is not None and interim is not None and interim != old_state:
                    # The old points must not stay broader than the new ACL after the commit.
                    self.index.set_points_payload(old_chunk_ids, interim.as_dict())
                session.commit()
            except Exception:
                session.rollback()
                self._undo_replace(new_points, sheet_dir, old_chunk_ids, old_state, interim)
                raise

        # After commit: remove the previous version, then switch the new points on.
        try:
            self.index.delete_points(old_chunk_ids)
        except Exception as exc:
            notes.add("cleanup_pending")
            log.error(
                "stale_points_not_deleted",
                document_id=str(doc_id),
                count=len(old_chunk_ids),
                error_type=type(exc).__name__,
            )
        for old_dir in old_sheet_dirs:
            if old_dir != sheet_dir:
                shutil.rmtree(old_dir, ignore_errors=True)
        try:
            self.index.set_state(doc_id, new_state)
        except Exception as exc:
            notes.add("sync_pending")
            log.error(
                "payload_sync_pending", document_id=str(doc_id), error_type=type(exc).__name__
            )
        return doc_id, len(new_chunks), notes

    def _undo_replace(
        self,
        new_points: list[PointInput],
        sheet_dir: Path,
        old_chunk_ids: list[uuid.UUID],
        old_state: DocPayload | None,
        interim: DocPayload | None,
    ) -> None:
        """Best effort after a failed replace; whatever fails here leaves Qdrant narrower."""
        try:
            self.index.delete_points([p.chunk_id for p in new_points])
            if old_state is not None and interim is not None and interim != old_state:
                self.index.set_points_payload(old_chunk_ids, old_state.as_dict())
        except Exception as exc:
            log.error("rollback_cleanup_failed", error_type=type(exc).__name__)
        shutil.rmtree(sheet_dir, ignore_errors=True)

    def _table_name(
        self, session: Session, doc_id: uuid.UUID, path: str, sheet: str, used: set[str]
    ) -> str:
        """Unique DuckDB table name; sheets whose names sanitise alike get _2, _3, ..."""
        stem = sanitise_identifier(Path(path).stem, "file")[:36]
        base = f"{stem}__{sanitise_identifier(sheet, 'sheet')}"[:55]
        for n in range(1, 10_000):
            candidate = base if n == 1 else f"{base}_{n}"
            if candidate in used:
                continue
            owner = session.scalar(
                select(SheetTable.document_id).where(SheetTable.table_name == candidate)
            )
            if owner is None or owner == doc_id:
                return candidate
        raise RuntimeError("no free table name")  # pragma: no cover - 10k collisions

    # ------------------------------------------------------ verify / reconcile
    def _verify_points(self, session: Session, doc: Document) -> list[str]:
        """Make Qdrant match PostgreSQL for one document: delete stray points, rebuild missing
        ones from the stored chunk text, rewrite payloads that differ. Returns what was done."""
        expected = _state(doc)
        chunks = {
            c.id: c for c in session.scalars(select(Chunk).where(Chunk.document_id == doc.id))
        }
        points = self.index.point_payloads(doc.id)
        repairs: list[str] = []

        stray = [pid for pid in points if pid not in chunks]
        if stray:
            self.index.delete_points(stray)
            repairs.append(f"deleted {len(stray)} stray point(s)")

        missing = [chunks[cid] for cid in chunks if cid not in points]
        if missing:
            vectors = self.embedder.embed_documents([c.text for c in missing])
            self.index.upsert(
                [
                    PointInput(
                        chunk_id=c.id,
                        document_id=doc.id,
                        text=c.text,
                        dense=vec,
                        allowed_roles=list(expected.allowed_roles),
                        status=expected.status,
                        department=expected.department,
                        classification=expected.classification,
                        injection_flag=c.injection_flag,
                    )
                    for c, vec in zip(missing, vectors, strict=True)
                ]
            )
            repairs.append(f"rebuilt {len(missing)} missing point(s)")

        kept = {pid: p for pid, p in points.items() if pid in chunks}
        if any(not expected.matches(p) for p in kept.values()):
            self.index.set_state(doc.id, expected)
            repairs.append("payload rewritten from PostgreSQL")
        flags = [
            pid for pid, p in kept.items() if p.get("injection_flag") != chunks[pid].injection_flag
        ]
        for flag in (True, False):
            ids = [pid for pid in flags if chunks[pid].injection_flag is flag]
            self.index.set_points_payload(ids, {"injection_flag": flag})
        if repairs:
            log.warning("qdrant_repaired", document_id=str(doc.id), repairs=repairs)
        return repairs

    def reconcile(self, *, wait_s: float | None = None) -> RunReport:
        """Rebuild Qdrant state and on-disk files from PostgreSQL (the source of truth):
        per-document payloads and points, orphan points, orphan sheet/upload files."""
        with self.exclusive(wait_s):
            self.index.ensure_collection()
            run_id = self.start_run("reconcile")
            report = RunReport(run_id)
            try:
                with self.sessions() as session:
                    doc_ids = list(
                        session.scalars(select(Document.id).order_by(Document.source_path))
                    )
                for doc_id in doc_ids:
                    report.outcomes.append(self._record(run_id, self._reconcile_doc(doc_id)))
                report.outcomes.append(self._record(run_id, self._delete_orphan_points()))
                files = self._delete_orphan_files()
                if files:
                    report.outcomes.append(self._record(run_id, files))
            finally:
                self.finish_run(run_id)
            return report

    def _reconcile_doc(self, doc_id: uuid.UUID) -> FileOutcome:
        started = time.perf_counter()
        source_path = str(doc_id)
        try:
            with self.sessions() as session:
                doc = session.get(Document, doc_id)
                if doc is None:
                    return FileOutcome(source_path, "deleted", "gone during reconcile", doc_id)
                source_path = doc.source_path
                repairs = self._verify_points(session, doc)
        except Exception as exc:
            log.error("reconcile_failed", document_id=str(doc_id), error_type=type(exc).__name__)
            return FileOutcome(
                source_path,
                "index_error",
                _error("reconcile failed", exc),
                doc_id,
                None,
                _ms(started),
            )
        status = "reconciled" if repairs else "in_sync"
        return FileOutcome(
            source_path, status, "; ".join(repairs) or None, doc_id, None, _ms(started)
        )

    def _delete_orphan_points(self) -> FileOutcome:
        started = time.perf_counter()
        try:
            with self.sessions() as session:
                known_docs = {str(d) for d in session.scalars(select(Document.id))}
            orphans = [
                pid
                for pid, doc_id in self.index.point_documents().items()
                if doc_id is None or doc_id not in known_docs
            ]
            self.index.delete_points(orphans)
        except Exception as exc:
            log.error("orphan_cleanup_failed", error_type=type(exc).__name__)
            return FileOutcome(
                "<orphan points>",
                "index_error",
                _error("orphan cleanup failed", exc),
                duration_ms=_ms(started),
            )
        return FileOutcome(
            "<orphan points>",
            "orphans_deleted" if orphans else "in_sync",
            f"{len(orphans)} point(s) without a document deleted" if orphans else None,
            duration_ms=_ms(started),
        )

    def _delete_orphan_files(self) -> FileOutcome | None:
        """Sheet version dirs and upload files PostgreSQL no longer references; staged uploads
        (safe: we hold the lock, so no upload is in flight)."""
        removed = 0
        with self.sessions() as session:
            doc_rows = session.execute(select(Document.id, Document.source_path)).all()
            sheet_dirs = {
                Path(p).parent.resolve() for p in session.scalars(select(SheetTable.parquet_path))
            }
        known_ids = {str(d) for d, _ in doc_rows}
        upload_paths = {
            (self.settings.data_dir / p).resolve()
            for _, p in doc_rows
            if p.startswith(UPLOAD_PREFIX)
        }
        sheets_root = self.settings.data_dir / "sheets"
        if sheets_root.is_dir():
            for doc_dir in sheets_root.iterdir():
                if doc_dir.name not in known_ids:
                    shutil.rmtree(doc_dir, ignore_errors=True)
                    removed += 1
                    continue
                for version_dir in doc_dir.iterdir():
                    if version_dir.resolve() not in sheet_dirs:
                        shutil.rmtree(version_dir, ignore_errors=True)
                        removed += 1
        uploads_root = self.settings.data_dir / UPLOAD_PREFIX.rstrip("/")
        if uploads_root.is_dir():
            for item in uploads_root.iterdir():
                if item.name == STAGING_DIR:
                    shutil.rmtree(item, ignore_errors=True)
                elif item.is_file() and item.resolve() not in upload_paths:
                    item.unlink(missing_ok=True)
                    removed += 1
        if not removed:
            return None
        return FileOutcome("<orphan files>", "orphans_deleted", f"{removed} path(s) removed")

    # ------------------------------------------------------- ACL, delete, prune
    def update_acl(
        self,
        document_id: uuid.UUID,
        roles: frozenset[Role],
        run_source: str = "api",
        triggered_by: uuid.UUID | None = None,
        wait_s: LockWait = "api",
    ) -> FileOutcome | None:
        """Change an uploaded document's ACL. Manifest-managed documents raise
        ManifestManagedError: the manifest would silently revert the change on the next run."""
        with self.exclusive(wait_s):
            with self.sessions() as session:
                doc = session.get(Document, document_id)
                if doc is None:
                    return None
                if not doc.source_path.startswith(UPLOAD_PREFIX):
                    raise ManifestManagedError(doc.source_path)
                old = _state(doc)
                doc.acl_rows = [DocumentAcl(role=r) for r in sorted(roles)]
                synced = self._transition(session, doc.id, old, _state(doc))
                outcome = FileOutcome(
                    doc.source_path,
                    "acl_updated" if synced else "sync_pending",
                    None if synced else SYNC_PENDING_MSG,
                    doc.id,
                )
            run_id = self.start_run(run_source, triggered_by)
            self._record(run_id, outcome)
            self.finish_run(run_id)
            return outcome

    def delete_document(
        self,
        document_id: uuid.UUID,
        run_source: str = "api",
        triggered_by: uuid.UUID | None = None,
        wait_s: LockWait = "api",
    ) -> FileOutcome | None:
        with self.exclusive(wait_s):
            with self.sessions() as session:
                if session.get(Document, document_id) is None:
                    return None
            run_id = self.start_run(run_source, triggered_by)
            try:
                outcome = self._record(run_id, self._delete(document_id))
                for extra in self.refresh_supersession():
                    self._record(run_id, extra)
            finally:
                self.finish_run(run_id)
            return outcome

    def _delete(self, document_id: uuid.UUID) -> FileOutcome:
        """Qdrant first: if PostgreSQL then fails, Qdrant is narrower (safe) and the next run or
        reconcile rebuilds the points. Never raises."""
        started = time.perf_counter()
        source_path = str(document_id)
        try:
            with self.sessions() as session:
                doc = session.get(Document, document_id)
                if doc is None:
                    return FileOutcome(source_path, "deleted", "already gone", document_id)
                source_path = doc.source_path
                self.index.delete_document(document_id)
                session.delete(doc)  # cascades to ACL, chunks, sheet tables
                session.commit()
        except Exception as exc:
            log.error("delete_failed", document_id=str(document_id), error_type=type(exc).__name__)
            return FileOutcome(
                source_path,
                "index_error",
                _error("delete failed", exc),
                document_id,
                None,
                _ms(started),
            )
        shutil.rmtree(self.settings.data_dir / "sheets" / str(document_id), ignore_errors=True)
        if source_path.startswith(UPLOAD_PREFIX):
            (self.settings.data_dir / source_path).unlink(missing_ok=True)
        return FileOutcome(source_path, "deleted", None, document_id, None, _ms(started))

    def _prune(self, keep: set[str]) -> list[FileOutcome]:
        """Delete manifest-managed documents not in `keep` (dropped from the manifest, or whose
        file is gone). Uploads are never pruned."""
        with self.sessions() as session:
            stale = [
                d.id
                for d in session.scalars(select(Document).order_by(Document.source_path))
                if d.source_path not in keep and not d.source_path.startswith(UPLOAD_PREFIX)
            ]
        return [self._delete(doc_id) for doc_id in stale]

    def refresh_supersession(self) -> list[FileOutcome]:
        """A document is superseded iff another stored document names it in `supersedes`.

        Returns outcomes only for problems (never raises): Qdrant is narrowed before the commit
        (active -> superseded) and widened after it (superseded -> active).
        """
        try:
            with self.sessions() as session:
                docs = list(session.scalars(select(Document)))
                # An upload may supersede only another upload: the manifest is the source of
                # truth for manifest-managed documents, including their status (ADR 0010).
                superseded = {
                    d.supersedes_path
                    for d in docs
                    if d.supersedes_path
                    and (
                        not d.source_path.startswith(UPLOAD_PREFIX)
                        or d.supersedes_path.startswith(UPLOAD_PREFIX)
                    )
                }
                changes: list[tuple[Document, DocPayload, DocPayload]] = []
                for doc in docs:
                    status = "superseded" if doc.source_path in superseded else "active"
                    if doc.status != status:
                        old = _state(doc)
                        doc.status = status
                        changes.append((doc, old, _state(doc)))
                if not changes:
                    return []
                interims = [(doc, old.narrowest(new), old, new) for doc, old, new in changes]
                try:
                    for doc, interim, old, _ in interims:
                        if interim != old:
                            self.index.set_state(doc.id, interim)
                    session.commit()
                except Exception:
                    session.rollback()
                    raise
                problems = []
                for doc, interim, _, new in interims:
                    if interim != new:
                        try:
                            self.index.set_state(doc.id, new)
                        except Exception as exc:
                            log.error(
                                "payload_sync_pending",
                                document_id=str(doc.id),
                                error_type=type(exc).__name__,
                            )
                            problems.append(
                                FileOutcome(
                                    doc.source_path, "sync_pending", SYNC_PENDING_MSG, doc.id
                                )
                            )
                return problems
        except Exception as exc:
            log.error("supersession_failed", error_type=type(exc).__name__)
            return [
                FileOutcome(
                    "<supersession>", "index_error", _error("supersession update failed", exc)
                )
            ]


def build_ingestion_service(settings: Settings) -> IngestionService:
    from rag.db.session import get_sessionmaker
    from rag.index.qdrant_store import get_chunk_index
    from rag.providers.embeddings import get_embedder

    return IngestionService(get_sessionmaker(), get_chunk_index(), get_embedder(), settings)


def default_parsers(settings: Settings) -> dict[str, Parser]:
    from rag.ingest.pdf import count_tokens, parse_pdf

    def counter(text: str) -> int:
        return count_tokens(settings.chunk_tokenizer, settings.chunk_max_tokens, text)

    return {
        ".pdf": lambda p: parse_pdf(p, settings.chunk_tokenizer, settings.chunk_max_tokens),
        ".csv": lambda p: parse_csv(p, settings.sheet_rows_per_chunk, counter),
        ".xlsx": lambda p: parse_xlsx(p, settings.sheet_rows_per_chunk, counter),
    }


def _ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)
