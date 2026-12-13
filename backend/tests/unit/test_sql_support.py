"""Grounding analytics answers in SQL result rows (review item 21)."""

import uuid

from rag.sql.execute import SqlResult, SqlSource
from rag.sql.support import numbers_in, result_block, unsupported_numbers


def result() -> SqlResult:
    return SqlResult(
        sql="SELECT region, SUM(amount) AS total FROM sales__q1 GROUP BY region LIMIT 200",
        columns=["region", "total", "share"],
        rows=[["North", 1234.5678, 0.25], ["South", 98000, 0.75], ["Region 7", None, None]],
        row_count=3,
        truncated=False,
        sources=[
            SqlSource(uuid.UUID(int=1), "Sales 2026", "sales.xlsx", "Q1", "sales__q1", "A1:C4")
        ],
    )


def test_numbers_in_ignores_citations() -> None:
    assert numbers_in("Total is 1,234.57 [1] and 98000 [2].") == ["1,234.57", "98000"]


def test_grounded_answer_has_no_unsupported_numbers() -> None:
    answer = "North totals 1,234.57 [1], South 98,000 (75%), across 3 regions; North 1235."
    assert unsupported_numbers(answer, result()) == []


def test_hallucinated_aggregate_is_flagged() -> None:
    answer = "The grand total is 99,234.57 and North is 1,300."
    assert unsupported_numbers(answer, result()) == ["99,234.57", "1,300"]


def test_numbers_from_question_and_string_cells_are_allowed() -> None:
    assert unsupported_numbers("Region 7 in 2026 had no data.", result(), ["for 2026?"]) == []
    assert unsupported_numbers("Region 8 had no data.", result()) == ["8"]


def test_precision_matters() -> None:
    # 1234.5678 supports 1234.6 and 1234.57 but not 1234.50
    assert unsupported_numbers("1234.6 and 1234.57", result()) == []
    assert unsupported_numbers("1234.50", result()) == ["1234.50"]


def test_result_block_is_delimited_and_bounded() -> None:
    block = result_block(result())
    assert block.startswith("<sql_result>") and block.endswith("</sql_result>")
    assert "Sales 2026 / sheet Q1 / A1:C4" in block
    assert "North | 1234.5678 | 0.25" in block
    small = result_block(result(), max_rows=1)
    assert "... 2 more rows not shown" in small
