"""Parser output shared by the PDF and spreadsheet parsers."""

from dataclasses import dataclass, field
from typing import Any, Literal

ChunkType = Literal["text", "table", "sheet_rows"]


@dataclass(frozen=True)
class ParsedChunk:
    text: str  # what is embedded and shown in citations (includes headings / sheet header)
    chunk_type: ChunkType
    token_count: int
    page_start: int | None = None
    page_end: int | None = None
    section_path: str | None = None
    sheet_name: str | None = None
    cell_range: str | None = None


@dataclass(frozen=True)
class ColumnSpec:
    name: str  # sanitised SQL identifier
    source_name: str  # header as written in the file
    sql_type: Literal["BIGINT", "DOUBLE", "VARCHAR"]


@dataclass(frozen=True)
class ParsedSheet:
    sheet_name: str
    columns: list[ColumnSpec]
    rows: list[list[Any]]
    cell_range: str  # range of header + data in the source sheet, e.g. A1:E31


@dataclass
class ParseResult:
    chunks: list[ParsedChunk]
    sheets: list[ParsedSheet] = field(default_factory=list)
    page_count: int | None = None
    warnings: list[str] = field(default_factory=list)


class ParseError(Exception):
    """The file could not be parsed. The message is shown in the ingestion report."""


# Column widths in `chunks` / `sheet_tables` (models.py). Parsers clamp to them so one long
# heading trail or file name cannot fail a whole file.
SECTION_PATH_MAX = 1000
SHEET_NAME_MAX = 200
_ELLIPSIS = "... > "


def clamp_section_path(headings: list[str], limit: int = SECTION_PATH_MAX) -> str | None:
    """Join headings with ' > '; if too long, keep the innermost headings behind a '... > '."""
    if not headings:
        return None
    joined = " > ".join(headings)
    if len(joined) <= limit:
        return joined
    kept: list[str] = []
    budget = limit - len(_ELLIPSIS)
    for heading in reversed(headings):
        extra = len(heading) + (3 if kept else 0)
        if extra > budget:
            break
        kept.insert(0, heading)
        budget -= extra
    if not kept:  # the innermost heading alone is too long: keep its tail
        return "..." + headings[-1][-(limit - 3) :]
    return _ELLIPSIS + " > ".join(kept)


def clamp_sheet_name(name: str, limit: int = SHEET_NAME_MAX) -> str:
    return name if len(name) <= limit else name[: limit - 3] + "..."
