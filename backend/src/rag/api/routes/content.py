"""Reading content: the readable document listing and citation previews.

Both go through the single access rule in `rag.access`. A chunk that is forbidden, superseded,
nonexistent or not even a valid id gets the same `404 {"detail": "Not found"}`, so the endpoint
cannot be used as an existence oracle.
"""

import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from rag.access import get_readable_chunk, get_readable_document, readable_document_clause
from rag.auth.deps import CurrentPrincipal
from rag.db.models import Document
from rag.db.session import get_session

router = APIRouter(tags=["content"])
DbSession = Annotated[Session, Depends(get_session)]


def _not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")


class DocumentItem(BaseModel):
    id: uuid.UUID
    title: str
    source_path: str
    department: str
    classification: str
    file_type: str
    page_count: int | None
    effective_date: date | None
    status: str


class ChunkPreview(BaseModel):
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    title: str
    source_path: str
    text: str
    page_start: int | None
    page_end: int | None
    section_path: str | None
    sheet_name: str | None
    cell_range: str | None


@router.get("/documents", response_model=list[DocumentItem])
def list_documents(principal: CurrentPrincipal, session: DbSession) -> list[DocumentItem]:
    docs = session.scalars(
        select(Document)
        .where(readable_document_clause(principal.roles))
        .order_by(Document.title, Document.source_path)
    )
    return [
        DocumentItem(
            id=d.id,
            title=d.title,
            source_path=d.source_path,
            department=d.department,
            classification=d.classification,
            file_type=d.file_type,
            page_count=d.page_count,
            effective_date=d.effective_date,
            status=d.status,
        )
        for d in docs
    ]


@router.get("/chunks/{chunk_id}", response_model=ChunkPreview)
def get_chunk(chunk_id: str, principal: CurrentPrincipal, session: DbSession) -> ChunkPreview:
    # Parsed by hand so a malformed id is the same 404 as a forbidden one, not a 422.
    try:
        cid = uuid.UUID(chunk_id)
    except ValueError:
        raise _not_found() from None
    chunk = get_readable_chunk(session, principal.roles, cid)
    if chunk is None:
        raise _not_found()
    doc = get_readable_document(session, principal.roles, chunk.document_id)
    if doc is None:  # ACL changed between the two reads
        raise _not_found()
    return ChunkPreview(
        chunk_id=chunk.id,
        document_id=doc.id,
        title=doc.title,
        source_path=doc.source_path,
        text=chunk.text,
        page_start=chunk.page_start,
        page_end=chunk.page_end,
        section_path=chunk.section_path,
        sheet_name=chunk.sheet_name,
        cell_range=chunk.cell_range,
    )
