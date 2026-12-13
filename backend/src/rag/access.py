"""The single access rule, as reusable SQL predicates and a Qdrant filter.

A user may read a document iff its status is 'active' and the user's roles (loaded from
PostgreSQL for this request) intersect the document's ACL. Nothing else grants access: admin has
no implicit read access to content. Every read path (retrieval, citations, previews, listings,
spreadsheet tables, conversation history) goes through these helpers.
"""

import uuid
from collections.abc import Collection, Iterable

from qdrant_client import models
from sqlalchemy import ColumnElement, and_, exists, select
from sqlalchemy.orm import Session

from rag.auth.roles import Role
from rag.db.models import Chunk, Document, DocumentAcl, SheetTable


def readable_document_clause(roles: Collection[Role]) -> ColumnElement[bool]:
    """SQL predicate on `Document`: active and ACL intersects `roles`. Empty roles -> false."""
    role_list = sorted(roles)
    if not role_list:
        return Document.id.is_(None)  # never true for a primary key: deny by default
    return and_(
        Document.status == "active",
        exists(
            select(DocumentAcl.document_id).where(
                DocumentAcl.document_id == Document.id, DocumentAcl.role.in_(role_list)
            )
        ),
    )


def readable_chunk_ids(
    session: Session, roles: Collection[Role], chunk_ids: Iterable[uuid.UUID]
) -> set[uuid.UUID]:
    """Re-check candidate chunk ids against PostgreSQL (defense in depth after Qdrant)."""
    ids = list(chunk_ids)
    if not ids:
        return set()
    rows = session.scalars(
        select(Chunk.id)
        .join(Document, Document.id == Chunk.document_id)
        .where(Chunk.id.in_(ids), readable_document_clause(roles))
    )
    return set(rows)


def get_readable_chunk(
    session: Session, roles: Collection[Role], chunk_id: uuid.UUID
) -> Chunk | None:
    """Forbidden and nonexistent both return None, so callers answer identically."""
    return session.scalar(
        select(Chunk)
        .join(Document, Document.id == Chunk.document_id)
        .where(Chunk.id == chunk_id, readable_document_clause(roles))
    )


def get_readable_document(
    session: Session, roles: Collection[Role], document_id: uuid.UUID
) -> Document | None:
    return session.scalar(
        select(Document).where(Document.id == document_id, readable_document_clause(roles))
    )


def readable_sheet_tables(session: Session, roles: Collection[Role]) -> list[SheetTable]:
    return list(
        session.scalars(
            select(SheetTable)
            .join(Document, Document.id == SheetTable.document_id)
            .where(readable_document_clause(roles))
            .order_by(SheetTable.table_name)
        )
    )


def qdrant_access_filter(roles: Collection[Role]) -> models.Filter:
    """Qdrant payload filter with the same rule. With no roles it matches nothing."""
    role_list = sorted(str(r) for r in roles)
    if not role_list:
        # A filter no point can satisfy: deny by default rather than "no filter".
        return models.Filter(
            must=[
                models.FieldCondition(key="allowed_roles", match=models.MatchAny(any=["__none__"]))
            ]
        )
    return models.Filter(
        must=[
            models.FieldCondition(key="status", match=models.MatchValue(value="active")),
            models.FieldCondition(key="allowed_roles", match=models.MatchAny(any=role_list)),
        ]
    )
