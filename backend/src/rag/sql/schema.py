"""Which spreadsheet tables a user may query, and how they are described to the SQL planner.

The permitted set comes only from `rag.access.readable_sheet_tables` (roles loaded from
PostgreSQL for this request). Tables outside it are never described, validated or loaded.
"""

import re
import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field

import duckdb
from sqlalchemy import select
from sqlalchemy.orm import Session

from rag.access import readable_document_clause, readable_sheet_tables
from rag.auth.roles import Role
from rag.db.models import Document
from rag.log import get_logger

log = get_logger(__name__)

_CONTROL = re.compile(r"[\x00-\x1f\x7f\s]+")


@dataclass(frozen=True, slots=True)
class ColumnInfo:
    name: str
    type: str


@dataclass(frozen=True, slots=True)
class TableInfo:
    table_name: str
    sheet_name: str
    document_id: uuid.UUID
    title: str
    source_path: str
    cell_range: str
    columns: tuple[ColumnInfo, ...]
    row_count: int
    # Server-side only: never put into prompts, responses or logs.
    parquet_path: str = field(default="", repr=False, compare=False)


def permitted_tables(session: Session, roles: Collection[Role]) -> list[TableInfo]:
    """Sheet tables of active documents whose ACL intersects `roles`, ordered by table name."""
    sheets = readable_sheet_tables(session, roles)
    if not sheets:
        return []
    doc_ids = {s.document_id for s in sheets}
    docs = {
        row.id: (row.title, row.source_path)
        for row in session.execute(
            select(Document.id, Document.title, Document.source_path).where(
                Document.id.in_(doc_ids), readable_document_clause(roles)
            )
        )
    }
    out: list[TableInfo] = []
    for s in sheets:
        if s.document_id not in docs:  # revoked between the two queries: deny
            continue
        title, source_path = docs[s.document_id]
        out.append(
            TableInfo(
                table_name=s.table_name,
                sheet_name=s.sheet_name,
                document_id=s.document_id,
                title=title,
                source_path=source_path,
                cell_range=s.cell_range,
                columns=tuple(ColumnInfo(str(c["name"]), str(c["type"])) for c in s.columns),
                row_count=s.row_count,
                parquet_path=s.parquet_path,
            )
        )
    return out


def _clean(text: str, max_len: int) -> str:
    """Untrusted text for the prompt: one line, bounded, quotes escaped."""
    one_line = _CONTROL.sub(" ", text).strip()
    if len(one_line) > max_len:
        one_line = one_line[: max_len - 1] + "…"
    return one_line.replace("'", "''")


Samples = Mapping[str, Mapping[str, Sequence[str]]]


def load_samples(
    tables: Sequence[TableInfo], per_column: int = 3, scan_rows: int = 50
) -> dict[str, dict[str, list[str]]]:
    """A few distinct non-null values per column, read from the server-built Parquet files.

    Values are untrusted spreadsheet data; `describe_schema` quotes and truncates them.
    A table whose file cannot be read simply gets no samples.
    """
    out: dict[str, dict[str, list[str]]] = {}
    con = duckdb.connect(":memory:", config={"threads": 1, "autoload_known_extensions": False})
    try:
        for t in tables:
            if not t.parquet_path:
                continue
            try:
                cur = con.execute(
                    "SELECT * FROM read_parquet(?) LIMIT ?", [t.parquet_path, scan_rows]
                )
                names = [d[0] for d in cur.description or []]
                rows = cur.fetchall()
            except duckdb.Error:
                log.warning("sql_sample_unavailable", table=t.table_name)
                continue
            per_table: dict[str, list[str]] = {}
            for i, name in enumerate(names):
                seen: list[str] = []
                for row in rows:
                    value = row[i]
                    if value is None:
                        continue
                    text = str(value)
                    if text not in seen:
                        seen.append(text)
                    if len(seen) >= per_column:
                        break
                per_table[name] = seen
            out[t.table_name] = per_table
    finally:
        con.close()
    return out


def describe_schema(
    tables: Sequence[TableInfo], max_chars: int = 4000, samples: Samples | None = None
) -> str:
    """Compact schema text for the planner prompt: tables, typed columns, a few sample values.

    Stops adding tables once `max_chars` would be exceeded and says so.
    """
    parts: list[str] = []
    used = 0
    for t in tables:
        lines = [
            f"TABLE {t.table_name} -- sheet '{_clean(t.sheet_name, 80)}' of "
            f"'{_clean(t.title, 120)}', {t.row_count} rows"
        ]
        table_samples = (samples or {}).get(t.table_name, {})
        for c in t.columns:
            line = f"  {c.name} {c.type}"
            values = table_samples.get(c.name, [])
            if values:
                shown = ", ".join(
                    v if c.type in ("BIGINT", "DOUBLE") else f"'{_clean(v, 40)}'" for v in values
                )
                line += f"  e.g. {shown}"
            lines.append(line)
        block = "\n".join(lines)
        if used + len(block) + 1 > max_chars:
            parts.append("(more tables omitted)")
            break
        parts.append(block)
        used += len(block) + 1
    return "\n".join(parts)
