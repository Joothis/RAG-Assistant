"""Admin document management: upload with ACL, list metadata, change ACL, delete, reports.

Admin sees management metadata only (title, ACL, status, counts), never chunk text (ADR 0003).
Unknown ids return 404.

- Uploads are size-checked from Content-Length before the body is read (413/411), streamed to a
  private staging path, and moved to uploads/<name> only if ingestion succeeded. Uploading a name
  that already belongs to a document returns 409 unless `replace=true`.
- ACL edits through the API are allowed only for uploaded documents. Manifest-managed documents
  return 409: the manifest is their source of truth and the next ingestion run would revert it.
- `supersedes` on an upload may name only another upload (422 otherwise): an upload must not
  change the status of a manifest-managed document.
- While another ingestion operation holds the lock, write endpoints return 503 with Retry-After.
"""

import re
import shutil
import uuid
from collections.abc import Callable, Coroutine
from datetime import date, datetime
from typing import Annotated, Any

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from rag.auth.deps import Principal, require_role
from rag.auth.roles import Role
from rag.config import Settings, get_settings
from rag.db.models import Chunk, Document, IngestionEvent, IngestionRun
from rag.db.session import get_session
from rag.ingest.manifest import Classification, ManifestEntry
from rag.ingest.service import (
    STAGING_DIR,
    SUPPORTED,
    UPLOAD_PREFIX,
    DocumentExistsError,
    FileOutcome,
    IngestionBusyError,
    IngestionService,
    ManifestManagedError,
    build_ingestion_service,
)

# Room for the multipart framing and the form fields on top of the file itself.
MULTIPART_OVERHEAD_BYTES = 64 * 1024


class UploadLimitRoute(APIRoute):
    """Rejects an oversized POST from its Content-Length before FastAPI reads and parses the
    body (which happens before any dependency, including the admin check, runs)."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def limited(request: Request) -> Response:
            if request.method == "POST":
                factory = request.app.dependency_overrides.get(get_settings, get_settings)
                settings: Settings = factory()
                limit = settings.max_upload_mb * 1024 * 1024 + MULTIPART_OVERHEAD_BYTES
                length = request.headers.get("content-length")
                # Headers decode as latin-1: str.isdigit() accepts '²', which int() rejects.
                if length is None or not re.fullmatch(r"[0-9]{1,20}", length):
                    return JSONResponse(
                        {"detail": "Content-Length required"},
                        status_code=status.HTTP_411_LENGTH_REQUIRED,
                    )
                if int(length) > limit:
                    return JSONResponse(
                        {"detail": f"Limit is {settings.max_upload_mb} MB"},
                        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    )
            return await handler(request)

        return limited


router = APIRouter(prefix="/admin", tags=["admin: documents"], route_class=UploadLimitRoute)
AdminPrincipal = Annotated[Principal, Depends(require_role(Role.ADMIN))]
NOT_FOUND = HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
BUSY = HTTPException(
    status.HTTP_503_SERVICE_UNAVAILABLE,
    "Another ingestion operation is running; retry shortly",
    headers={"Retry-After": "10"},
)


def get_ingestion_service(settings: Annotated[Settings, Depends(get_settings)]) -> IngestionService:
    return build_ingestion_service(settings)


Service = Annotated[IngestionService, Depends(get_ingestion_service)]


class DocumentSummary(BaseModel):
    id: uuid.UUID
    source_path: str
    title: str
    department: str
    classification: str
    status: str
    file_type: str
    version: int
    allowed_roles: list[Role]
    chunk_count: int
    effective_date: date | None
    updated_at: datetime


class OutcomeResponse(BaseModel):
    source_path: str
    status: str
    message: str | None
    document_id: uuid.UUID | None
    chunk_count: int | None
    duration_ms: int | None

    @classmethod
    def of(cls, o: FileOutcome) -> "OutcomeResponse":
        return cls(
            source_path=o.source_path,
            status=o.status,
            message=o.message,
            document_id=o.document_id,
            chunk_count=o.chunk_count,
            duration_ms=o.duration_ms,
        )


class AclUpdate(BaseModel):
    allowed_roles: list[Role] = Field(min_length=1)


class EventResponse(BaseModel):
    run_id: uuid.UUID
    source_path: str
    status: str
    message: str | None
    chunk_count: int | None
    duration_ms: int | None
    created_at: datetime


def _safe_filename(name: str) -> str:
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", name.replace("\\", "/").split("/")[-1]).strip("._")
    return base[:120] or "upload"


@router.get("/documents")
def list_documents(
    _: AdminPrincipal, session: Annotated[Session, Depends(get_session)]
) -> list[DocumentSummary]:
    rows = session.execute(select(Chunk.document_id, func.count()).group_by(Chunk.document_id))
    counts = {doc_id: n for doc_id, n in rows}
    docs = session.scalars(select(Document).order_by(Document.source_path)).all()
    return [
        DocumentSummary(
            id=d.id,
            source_path=d.source_path,
            title=d.title,
            department=d.department,
            classification=d.classification,
            status=d.status,
            file_type=d.file_type,
            version=d.version,
            allowed_roles=sorted(d.allowed_roles),
            chunk_count=counts.get(d.id, 0),
            effective_date=d.effective_date,
            updated_at=d.updated_at,
        )
        for d in docs
    ]


@router.post("/documents", status_code=status.HTTP_201_CREATED)
def upload_document(
    principal: AdminPrincipal,
    service: Service,
    settings: Annotated[Settings, Depends(get_settings)],
    file: Annotated[UploadFile, File()],
    title: Annotated[str, Form(min_length=1, max_length=300)],
    department: Annotated[str, Form(min_length=1, max_length=50)],
    classification: Annotated[Classification, Form()],
    allowed_roles: Annotated[list[Role], Form(min_length=1)],
    effective_date: Annotated[date | None, Form()] = None,
    supersedes: Annotated[str | None, Form()] = None,
    replace: Annotated[bool, Form()] = False,
) -> OutcomeResponse:
    filename = _safe_filename(file.filename or "")
    suffix = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if suffix not in SUPPORTED:
        raise HTTPException(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, f"Supported types: {sorted(SUPPORTED)}"
        )
    if supersedes is not None and not supersedes.startswith(UPLOAD_PREFIX):
        # The manifest is the source of truth for its documents, status included (ADR 0010).
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"An upload can supersede only another upload ({UPLOAD_PREFIX}...)",
        )
    try:
        entry = ManifestEntry(
            path=f"{UPLOAD_PREFIX}{filename}",
            title=title,
            department=department,
            classification=classification,
            allowed_roles=frozenset(allowed_roles),
            effective_date=effective_date,
            supersedes=supersedes,
        )
    except ValidationError as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, exc.errors(include_url=False)
        ) from None

    limit = settings.max_upload_mb * 1024 * 1024
    staging = settings.data_dir / UPLOAD_PREFIX / STAGING_DIR / uuid.uuid4().hex
    staging.mkdir(parents=True)
    try:
        staged = staging / filename  # real name: CSV sheet names come from the file stem
        size = 0
        with staged.open("wb") as out:
            while block := file.file.read(1 << 20):
                size += len(block)
                if size > limit:
                    raise HTTPException(
                        status.HTTP_413_CONTENT_TOO_LARGE, f"Limit is {settings.max_upload_mb} MB"
                    )
                out.write(block)
        try:
            outcome = service.ingest_upload(
                staged, entry, triggered_by=principal.user.id, replace=replace
            )
        except DocumentExistsError:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"{entry.path} already exists; send replace=true to replace it",
            ) from None
        except IngestionBusyError:
            raise BUSY from None
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return OutcomeResponse.of(outcome)


@router.put("/documents/{document_id}/acl")
def update_acl(
    principal: AdminPrincipal, service: Service, document_id: uuid.UUID, body: AclUpdate
) -> OutcomeResponse:
    try:
        outcome = service.update_acl(
            document_id, frozenset(body.allowed_roles), triggered_by=principal.user.id
        )
    except ManifestManagedError:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This document's ACL comes from the ingestion manifest; change it there",
        ) from None
    except IngestionBusyError:
        raise BUSY from None
    if outcome is None:
        raise NOT_FOUND
    return OutcomeResponse.of(outcome)


@router.delete("/documents/{document_id}")
def delete_document(
    principal: AdminPrincipal, service: Service, document_id: uuid.UUID
) -> OutcomeResponse:
    try:
        outcome = service.delete_document(document_id, triggered_by=principal.user.id)
    except IngestionBusyError:
        raise BUSY from None
    if outcome is None:
        raise NOT_FOUND
    return OutcomeResponse.of(outcome)


@router.get("/ingestion/events")
def ingestion_events(
    _: AdminPrincipal,
    session: Annotated[Session, Depends(get_session)],
    run_id: uuid.UUID | None = None,
) -> list[EventResponse]:
    if run_id is None:
        run_id = session.scalar(
            select(IngestionRun.id).order_by(IngestionRun.started_at.desc()).limit(1)
        )
    events = session.scalars(
        select(IngestionEvent).where(IngestionEvent.run_id == run_id).order_by(IngestionEvent.id)
    ).all()
    return [
        EventResponse(
            run_id=e.run_id,
            source_path=e.source_path,
            status=e.status,
            message=e.message,
            chunk_count=e.chunk_count,
            duration_ms=e.duration_ms,
            created_at=e.created_at,
        )
        for e in events
    ]
