"""CSV and XLSX parsing.

Each sheet becomes:
- a typed table (written to Parquet for DuckDB analytics in milestone 5), and
- lookup chunks of N rows each, every chunk repeating the sheet name and header, with the exact
  source cell range for citations.

We parse spreadsheets ourselves rather than through Docling so we control sheet names, cell
ranges and column types (ADR 0008).
"""

import csv
import io
import re
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from rag.ingest.types import (
    ColumnSpec,
    ParsedChunk,
    ParsedSheet,
    ParseError,
    ParseResult,
    clamp_sheet_name,
)

TokenCounter = Callable[[str], int]
MAX_ROWS_PER_SHEET = 200_000
MAX_COLUMNS = 200
INT64_MIN, INT64_MAX = -(2**63), 2**63 - 1

_INT = re.compile(r"-?\d+")
_LEADING_ZERO = re.compile(r"-?0\d+")  # codes like 00042 stay text
_FLOAT = re.compile(r"-?\d*\.\d+")
_THOUSANDS = re.compile(r"-?\d{1,3}(?:,\d{3})+(?:\.\d+)?")  # 1,200 or 12,345.50


def sanitise_identifier(raw: str, fallback: str) -> str:
    name = re.sub(r"[^0-9a-zA-Z]+", "_", raw.strip()).strip("_").lower()
    if not name:
        name = fallback
    if name[0].isdigit():
        name = f"c_{name}"
    return name[:60]


def _unique(names: Sequence[str]) -> list[str]:
    seen: dict[str, int] = {}
    out: list[str] = []
    for name in names:
        count = seen.get(name, 0)
        seen[name] = count + 1
        out.append(name if count == 0 else f"{name}_{count + 1}")
    return out


def _coerce(value: Any) -> Any:
    """Normalise one cell for display and typing. CSV gives strings; numeric-looking strings
    become numbers, except codes with leading zeros. Empty -> None."""
    if value is None:
        return None
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, int | float):
        return value
    text = str(value).strip()
    if text == "":
        return None
    if _LEADING_ZERO.fullmatch(text):
        return text
    if _INT.fullmatch(text):
        number = int(text)
        return number if INT64_MIN <= number <= INT64_MAX else text
    if _FLOAT.fullmatch(text):
        return float(text)
    return text


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _numeric_column(values: list[Any]) -> list[Any]:
    """If a column is numbers plus strings with thousands separators ('1,200'), return it with
    those strings parsed; otherwise return it unchanged."""
    present = [v for v in values if v is not None]
    has_grouped = any(isinstance(v, str) and _THOUSANDS.fullmatch(v) for v in present)
    if not has_grouped or not all(
        _is_number(v) or (isinstance(v, str) and _THOUSANDS.fullmatch(v)) for v in present
    ):
        return values
    out: list[Any] = []
    for v in values:
        if isinstance(v, str):
            plain = v.replace(",", "")
            out.append(float(plain) if "." in plain else int(plain))
        else:
            out.append(v)
    return out


def _infer_type(values: list[Any]) -> str:
    present = [v for v in values if v is not None]
    if not present or not all(_is_number(v) for v in present):
        return "VARCHAR"
    ints = [v for v in present if isinstance(v, int)]
    if any(not INT64_MIN <= v <= INT64_MAX for v in ints):
        return "VARCHAR"  # exact value matters more than a numeric type
    return "BIGINT" if len(ints) == len(present) else "DOUBLE"


def _to_type(value: Any, sql_type: str) -> Any:
    if value is None:
        return None
    if sql_type == "BIGINT":
        return int(value)
    if sql_type == "DOUBLE":
        return float(value)
    return str(value)


def _collect(sheet_name: str, raw_rows: Iterable[Sequence[Any]]) -> list[tuple[int, list[Any]]]:
    """Coerce cells and keep non-empty rows with their 1-based row numbers. Streams the input and
    stops as soon as a limit is exceeded, so a huge sheet is never fully materialised."""
    numbered: list[tuple[int, list[Any]]] = []
    for row_no, raw in enumerate(raw_rows, start=1):
        cells = list(raw)
        # Find the last non-empty cell over the whole row before applying the column limit, so
        # data far to the right of an empty gap is rejected, never silently cut off.
        width = len(cells)
        while width and _coerce(cells[width - 1]) is None:
            width -= 1  # formatted but empty trailing cells
        if not width:
            continue
        if width > MAX_COLUMNS:
            raise ParseError(f"sheet '{sheet_name}' has more than {MAX_COLUMNS} columns")
        row = [_coerce(v) for v in cells[:width]]
        numbered.append((row_no, row))
        if len(numbered) > MAX_ROWS_PER_SHEET + 1:  # + header
            raise ParseError(
                f"sheet '{sheet_name}' has more than {MAX_ROWS_PER_SHEET} rows (limit)"
            )
    return numbered


def build_sheet(
    sheet_name: str,
    raw_rows: Iterable[Sequence[Any]],
    rows_per_chunk: int,
    count_tokens: TokenCounter,
) -> tuple[ParsedSheet | None, list[ParsedChunk], list[str]]:
    """Turn raw rows (first non-empty row = header) into a typed sheet plus lookup chunks."""
    warnings: list[str] = []
    sheet_name = clamp_sheet_name(sheet_name)
    numbered = _collect(sheet_name, raw_rows)
    if not numbered:
        warnings.append(f"sheet '{sheet_name}' is empty")
        return None, [], warnings
    header_row_no, header = numbered[0]
    data = numbered[1:]
    width = max(len(r) for _, r in numbered)

    source_names = [
        str(header[i]) if i < len(header) and header[i] is not None else f"column_{i + 1}"
        for i in range(width)
    ]
    names = _unique([sanitise_identifier(n, f"column_{i + 1}") for i, n in enumerate(source_names)])
    padded = [(no, [r[i] if i < len(r) else None for i in range(width)]) for no, r in data]
    # Typed values per column (thousands separators parsed); chunk text keeps the source text.
    typed_cols = [_numeric_column([r[i] for _, r in padded]) for i in range(width)]
    types = [_infer_type(col) for col in typed_cols]
    columns = [ColumnSpec(n, s, t) for n, s, t in zip(names, source_names, types, strict=True)]  # type: ignore[arg-type]
    typed_rows = [
        [_to_type(typed_cols[i][j], types[i]) for i in range(width)] for j in range(len(padded))
    ]

    last_col = get_column_letter(width)
    last_row = padded[-1][0] if padded else header_row_no
    sheet = ParsedSheet(
        sheet_name=sheet_name,
        columns=columns,
        rows=typed_rows,
        cell_range=f"A{header_row_no}:{last_col}{last_row}",
    )

    header_line = " | ".join(source_names)
    chunks: list[ParsedChunk] = []
    for start in range(0, len(padded), rows_per_chunk):
        group = padded[start : start + rows_per_chunk]
        lines = [f"Sheet: {sheet_name}", f"Columns: {header_line}"]
        for row_no, values in group:
            cells = ", ".join(
                f"{source_names[i]} = {v}" for i, v in enumerate(values) if v is not None
            )
            lines.append(f"Row {row_no}: {cells}")
        text = "\n".join(lines)
        chunks.append(
            ParsedChunk(
                text=text,
                chunk_type="sheet_rows",
                token_count=count_tokens(text),
                sheet_name=sheet_name,
                cell_range=f"A{group[0][0]}:{last_col}{group[-1][0]}",
            )
        )
    return sheet, chunks, warnings


def parse_csv(path: Path, rows_per_chunk: int, count_tokens: TokenCounter) -> ParseResult:
    try:
        text = path.read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ParseError(f"CSV is not valid UTF-8 (byte offset {exc.start})") from exc
    reader = csv.reader(io.StringIO(text))
    sheet, chunks, warnings = build_sheet(path.stem, reader, rows_per_chunk, count_tokens)
    if sheet is None:
        raise ParseError("CSV contains no data")
    return ParseResult(chunks=chunks, sheets=[sheet], warnings=warnings)


def parse_xlsx(path: Path, rows_per_chunk: int, count_tokens: TokenCounter) -> ParseResult:
    try:
        wb = load_workbook(path, read_only=True, data_only=True)
    except Exception as exc:  # message could quote content: report the class only
        raise ParseError(f"cannot open workbook: {exc.__class__.__name__}") from exc
    result = ParseResult(chunks=[])
    try:
        for ws in wb.worksheets:
            rows = ws.iter_rows(values_only=True)  # full width: _collect enforces the limit
            sheet, chunks, warnings = build_sheet(ws.title, rows, rows_per_chunk, count_tokens)
            result.warnings.extend(warnings)
            if sheet is not None:
                result.sheets.append(sheet)
                result.chunks.extend(chunks)
    finally:
        wb.close()
    if not result.sheets:
        raise ParseError("workbook contains no non-empty sheets")
    return result
