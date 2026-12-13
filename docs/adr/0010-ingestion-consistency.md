# 0010 — Ingestion keeps three stores consistent without distributed transactions

Status: accepted (2026-12-13), revised 2026-12-13 after the milestone 2 review

## Context
A document lives in PostgreSQL (metadata, ACL, chunks), Qdrant (vectors + ACL payload) and
Parquet files (sheets). There is no transaction spanning them. An update, ACL change or delete
must take effect in all three, and a failure must never widen access. The first version
committed PostgreSQL before updating the Qdrant payload, so a failed payload update after an ACL
narrowing left Qdrant broader than PostgreSQL, and a re-run saw "unchanged" and never repaired it.

## Options
1. Two-phase commit / outbox with a background worker.
2. Ordered writes with compensation, PostgreSQL as the source of truth, plus verification on every
   run and an explicit reconcile command.

## Choice
Option 2, ordered so that **Qdrant is never broader than PostgreSQL**:

- **Interim state.** For any change from payload `old` to `new`, the interim payload is
  `old ∩ new`: roles intersected, and a non-active status wins (`DocPayload.narrowest`).
- **ACL / metadata / supersession change:** write the interim payload to Qdrant, commit
  PostgreSQL, then write `new` to Qdrant. A narrowing is applied before the commit, a widening
  after it. If the first step or the commit fails, PostgreSQL rolls back and Qdrant is at most
  narrower. If the last step fails, the outcome is `sync_pending` (exit code 1) and Qdrant stays
  narrower until the next run or reconcile.
- **Content update / new document:** parse and embed; write new Parquet files to a new version
  directory; delete any point of the document that PostgreSQL does not list (a stray left by a
  killed process or a failed cleanup, which the final document-wide switch would otherwise turn
  on); upsert the new points with status `pending` (invisible to the access filter); narrow
  the old points to the interim payload; commit PostgreSQL; delete the old points and old Parquet
  files; then switch the document's points to the real status and ACL. On failure before the
  commit: roll back, delete the new points and files, restore the old points' payload.
- **Delete:** delete the Qdrant points first, then the PostgreSQL rows (cascade), then Parquet and
  the uploaded file. If PostgreSQL fails after Qdrant, the document is unsearchable (narrower) and
  the next run rebuilds its points.
- **Verification on every run.** A file whose bytes and pipeline settings are unchanged is not
  re-parsed, but its Qdrant points are compared with PostgreSQL: stray points are deleted,
  missing points are rebuilt from the stored chunk text, and payloads that differ are rewritten
  (status `repaired`). Drift or tampering is therefore repaired by the next ordinary run.
- **`rag-ingest reconcile`** does the same for every stored document, deletes points whose
  document no longer exists, and removes orphan Parquet version directories, upload files and
  staged uploads.
- **Idempotency key.** `documents.content_hash` stores SHA-256(file SHA-256 + pipeline
  fingerprint): ingest version, embedding provider/model/dimension, tokenizer, and per type the
  Docling versions and chunk size (PDF) or rows per chunk (sheets). Changing any of them
  re-ingests on the next run; `rag-ingest run --force` re-ingests regardless. No schema change.
- **Concurrency.** Every ingestion operation (CLI run, reconcile, upload, API ACL change, delete)
  holds one PostgreSQL session-level advisory lock. The CLI waits; the API waits briefly and then
  returns 503 with Retry-After.
- **Failure reporting.** One failing file never aborts a run; the run is always finished. Event
  messages and logs carry a reason and the exception class only, never exception text, and the
  engine uses `hide_parameters=True`, because SQL errors otherwise embed the chunk text. Docling
  failures are reported by status, component and module plus an error count; Docling's
  `error_message` (raw exception text, which can quote content or the staging path) is never
  stored or returned. Spreadsheet limits (rows, columns) are checked over the full row width, so
  data beyond the column limit fails the file instead of being cut off.
- **Source of truth for ACLs.** The manifest owns the ACL and metadata of the documents it lists
  and re-applies them on every run, so the API refuses ACL edits on them (409). Uploaded
  documents (`uploads/…`) are owned by the API. An upload may supersede only another upload
  (the API returns 422 otherwise, and supersession ignores such a link if one is stored), so an
  upload can never change the status of a manifest-managed document. `--prune` deletes manifest-managed documents that
  left the manifest or whose file is gone; without it a missing file is reported (exit code 1)
  and the stored document stays.

## Trade-off
Between steps a document can briefly be less visible than PostgreSQL says (pending new points, a
narrowed interim ACL, or a failed final widening). That is a miss, never a leak, and it converges
on the next run or reconcile. Qdrant can briefly hold extra points whose chunk ids are not (yet,
or any longer) in PostgreSQL; they carry no text, and retrieval (milestone 3) re-checks every
chunk id against PostgreSQL ACLs before any text is used. One lock serialises all ingestion,
which is fine for a single-node deployment; a worker/outbox is the production upgrade.
