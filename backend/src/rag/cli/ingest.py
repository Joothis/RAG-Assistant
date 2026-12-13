"""Ingestion CLI.

  rag-ingest run <folder> [--manifest <file>] [--prune] [--force]
        ingest a folder (manifest defaults to <folder>/manifest.yaml). Unchanged files are not
        re-parsed, but their Qdrant points are verified against PostgreSQL and repaired.
        --prune  delete stored manifest-managed documents that are no longer in the manifest or
                 whose file is gone (uploads are never pruned)
        --force  re-parse and re-embed every file even if bytes and settings are unchanged
  rag-ingest reconcile
        rewrite every document's Qdrant payload from PostgreSQL, rebuild missing points, delete
        orphan points and orphan sheet/upload files
  rag-ingest delete <source_path>    delete one document from every store
  rag-ingest events [--run <run_id>] show the per-file report of a run

The manifest is the source of truth for the ACL and metadata of the documents it lists; ACL edits
through the API are only allowed for uploaded documents.

Exit code 1 if any file failed to parse or index, a manifest entry has no file, or a Qdrant
payload update is still pending. Rejected files (no ACL) are expected and do not fail the run.
"""

import argparse
import sys
import uuid
from pathlib import Path

from sqlalchemy import select

from rag.config import get_settings
from rag.db.models import Document, IngestionEvent, IngestionRun
from rag.db.session import get_sessionmaker
from rag.ingest.service import FileOutcome, build_ingestion_service
from rag.log import configure_logging

FAILURES = {"parse_error", "index_error", "missing_file", "sync_pending"}


def _print(outcomes: list[FileOutcome]) -> None:
    width = max((len(o.source_path) for o in outcomes), default=10)
    for o in outcomes:
        chunks = "" if o.chunk_count is None else f"{o.chunk_count:>4} chunks"
        ms = "" if o.duration_ms is None else f"{o.duration_ms / 1000:6.1f}s"
        line = f"{o.source_path:<{width}}  {o.status:<26} {chunks:>11} {ms:>7}"
        print(line + (f"  {o.message}" if o.message else ""))


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="rag-ingest", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run")
    run.add_argument("folder", type=Path)
    run.add_argument("--manifest", type=Path)
    run.add_argument(
        "--prune",
        action="store_true",
        help="delete stored docs dropped from the manifest or whose file is gone",
    )
    run.add_argument(
        "--force", action="store_true", help="re-parse and re-embed even unchanged files"
    )
    sub.add_parser("reconcile")
    rm = sub.add_parser("delete")
    rm.add_argument("source_path")
    ev = sub.add_parser("events")
    ev.add_argument("--run", type=uuid.UUID)
    args = parser.parse_args()

    settings = get_settings()
    configure_logging("WARNING", json=False)
    service = build_ingestion_service(settings)

    if args.cmd in ("run", "reconcile"):
        if args.cmd == "run":
            manifest = args.manifest or args.folder / "manifest.yaml"
            report = service.ingest_directory(
                args.folder, manifest, prune=args.prune, force=args.force
            )
        else:
            report = service.reconcile()
        _print(report.outcomes)
        print(
            f"\nrun {report.run_id}: "
            + ", ".join(f"{k}={v}" for k, v in sorted(report.counts.items()))
        )
        sys.exit(1 if FAILURES & set(report.counts) else 0)

    if args.cmd == "delete":
        with get_sessionmaker()() as session:
            doc_id = session.scalar(
                select(Document.id).where(Document.source_path == args.source_path)
            )
        outcome = service.delete_document(doc_id, run_source="cli", wait_s=None) if doc_id else None
        if outcome is None:
            sys.exit(f"no document with source_path {args.source_path}")
        _print([outcome])
        sys.exit(1 if outcome.status in FAILURES else 0)

    with get_sessionmaker()() as session:
        run_id = args.run or session.scalar(
            select(IngestionRun.id).order_by(IngestionRun.started_at.desc()).limit(1)
        )
        events = session.scalars(
            select(IngestionEvent)
            .where(IngestionEvent.run_id == run_id)
            .order_by(IngestionEvent.id)
        ).all()
    _print(
        [
            FileOutcome(
                e.source_path, e.status, e.message, e.document_id, e.chunk_count, e.duration_ms
            )
            for e in events
        ]
    )


if __name__ == "__main__":
    main()
