"""Grounding for analytics answers (review item 21).

For route=analytics the evidence is the SQL result table, not retrieved chunks. This module
renders the result as an untrusted data block for the answer prompt and checks that every
number in a draft answer is backed by a result cell (allowing for rounding), by the row count,
or by the question itself.
"""

import re
from collections.abc import Iterable
from decimal import Decimal, InvalidOperation

from rag.sql.execute import SqlResult

_CITATION = re.compile(r"\[\d+\]")
_NUMBER = re.compile(r"(?<![\w.])-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|(?<![\w.])-?\d+(?:\.\d+)?")


def _cell_text(value: object) -> str:
    text = "" if value is None else str(value)
    return text.replace("|", "/").replace("\n", " ").replace("\r", " ")


def result_block(result: SqlResult, max_rows: int = 50, max_chars: int = 6000) -> str:
    """The result as a delimited, pipe-separated table for the answer prompt.

    Cell values are spreadsheet data and must be treated as untrusted by the prompt template.
    """
    sources = "; ".join(
        f"{s.title} / sheet {s.sheet_name} / {s.cell_range}" for s in result.sources
    )
    lines = [
        "<sql_result>",
        f"SQL: {result.sql}",
        f"Source: {sources or 'computed'}",
        f"Rows: {result.row_count}{' (truncated)' if result.truncated else ''}",
        " | ".join(result.columns),
    ]
    used = sum(len(line) + 1 for line in lines)
    shown = 0
    for row in result.rows[:max_rows]:
        line = " | ".join(_cell_text(v) for v in row)
        if used + len(line) + 1 > max_chars:
            break
        lines.append(line)
        used += len(line) + 1
        shown += 1
    if shown < result.row_count:
        lines.append(f"... {result.row_count - shown} more rows not shown")
    lines.append("</sql_result>")
    return "\n".join(lines)


def _to_decimal(token: str) -> Decimal | None:
    try:
        return Decimal(token.replace(",", ""))
    except InvalidOperation:
        return None


def numbers_in(text: str) -> list[str]:
    """Numeric tokens in `text`, ignoring citation markers like [1]."""
    return _NUMBER.findall(_CITATION.sub(" ", text))


def _allowed_values(result: SqlResult, extra_texts: Iterable[str]) -> list[Decimal]:
    values: list[Decimal] = [Decimal(result.row_count), Decimal(len(result.columns))]
    for row in result.rows:
        for v in row:
            if isinstance(v, bool) or v is None:
                continue
            if isinstance(v, int | float):
                d = _to_decimal(repr(v)) if isinstance(v, float) else Decimal(v)
                if d is not None and d.is_finite():
                    values.append(d)
            else:
                values.extend(d for t in numbers_in(str(v)) if (d := _to_decimal(t)) is not None)
    for text in extra_texts:
        values.extend(d for t in numbers_in(text) if (d := _to_decimal(t)) is not None)
    return values


def _supported(claim: Decimal, decimals: int, allowed: list[Decimal]) -> bool:
    tolerance = Decimal(1).scaleb(-decimals) / 2
    for v in allowed:
        for candidate in (v, v * 100):  # 0.25 in the result may be written as 25%
            if abs(candidate - claim) <= tolerance:
                return True
    return False


def unsupported_numbers(
    answer: str, result: SqlResult, extra_texts: Iterable[str] = ()
) -> list[str]:
    """Numbers in `answer` that no result cell (or the question in `extra_texts`) supports.

    A claim written with d decimals is supported by a value that rounds to it at d decimals, so
    "about 1,234.6" is backed by 1234.5678. An empty list means every number is grounded.
    """
    allowed = _allowed_values(result, extra_texts)
    missing: list[str] = []
    for token in numbers_in(answer):
        claim = _to_decimal(token)
        if claim is None:
            continue
        decimals = len(token.split(".", 1)[1]) if "." in token else 0
        if not _supported(claim, decimals, allowed):
            missing.append(token)
    return missing
