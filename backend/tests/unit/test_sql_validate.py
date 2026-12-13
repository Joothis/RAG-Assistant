"""sqlglot validator: allowed queries and LIMIT enforcement. Abuse cases: tests/security."""

import pytest

from rag.sql.errors import SqlErrorCode, SqlRejected
from rag.sql.validate import validate_sql

PERMITTED = ["sales__q1", "sales__q2"]


def ok(sql: str, row_limit: int = 100) -> tuple[str, str, frozenset[str]]:
    v = validate_sql(sql, PERMITTED, row_limit=row_limit)
    return v.sql, v.exec_sql, v.tables


def code_of(sql: str) -> SqlErrorCode:
    with pytest.raises(SqlRejected) as info:
        validate_sql(sql, PERMITTED, row_limit=100)
    return info.value.code


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT region, SUM(amount) AS total FROM sales__q1 GROUP BY region ORDER BY total DESC",
        "WITH q AS (SELECT * FROM sales__q1) SELECT COUNT(*) FROM q",
        "WITH a AS (SELECT * FROM sales__q1), b AS (SELECT * FROM a) SELECT * FROM b",
        "SELECT region FROM sales__q1 UNION ALL SELECT region FROM sales__q2",
        "SELECT region, RANK() OVER (ORDER BY amount DESC) AS r FROM sales__q1",
        "SELECT * FROM (SELECT region, amount FROM sales__q1) AS s WHERE amount > 10",
        "SELECT date_part('year', CURRENT_DATE) AS y",
        "SELECT a.region FROM sales__q1 a JOIN sales__q2 b ON a.region = b.region",
        "SELECT * FROM SALES__Q1",
        'SELECT * FROM "sales__q1";',
        "SELECT ROUND(AVG(amount), 2) AS avg_amount FROM sales__q1 WHERE region ILIKE '%north%'",
    ],
)
def test_allowed_queries(sql: str) -> None:
    shown, _run, tables = ok(sql)
    assert shown.upper().count("LIMIT") >= 1
    assert tables <= {"sales__q1", "sales__q2"}


def test_tables_used_excludes_ctes() -> None:
    _, _, tables = ok("WITH q AS (SELECT * FROM sales__q2) SELECT * FROM q")
    assert tables == {"sales__q2"}


def test_limit_appended_and_exec_limit_detects_truncation() -> None:
    shown, run, _ = ok("SELECT * FROM sales__q1", row_limit=50)
    assert shown.endswith("LIMIT 50")
    assert run.endswith("LIMIT 51")


def test_smaller_user_limit_is_kept() -> None:
    shown, run, _ = ok("SELECT * FROM sales__q1 LIMIT 5", row_limit=50)
    assert shown.endswith("LIMIT 5") and run.endswith("LIMIT 5")


def test_larger_or_odd_limits_are_capped() -> None:
    for sql in (
        "SELECT * FROM sales__q1 LIMIT 100000",
        "SELECT * FROM sales__q1 LIMIT 10 + 100000",
        "SELECT * FROM sales__q1 FETCH FIRST 100000 ROWS ONLY",
    ):
        shown, run, _ = ok(sql, row_limit=50)
        assert shown.endswith("LIMIT 50"), sql
        assert run.endswith("LIMIT 51"), sql


def test_fetch_first_is_a_limit() -> None:
    shown, run, _ = ok("SELECT * FROM sales__q1 FETCH FIRST 5 ROWS ONLY", row_limit=50)
    assert shown.endswith("LIMIT 5") and run.endswith("LIMIT 5")
    shown, run, _ = ok("SELECT * FROM sales__q1 OFFSET 2 ROWS FETCH NEXT 3 ROWS ONLY", row_limit=50)
    assert shown.endswith("LIMIT 3 OFFSET 2") and run.endswith("LIMIT 3 OFFSET 2")
    shown, run, _ = ok("SELECT * FROM sales__q1 FETCH FIRST ROW ONLY", row_limit=50)
    assert shown.endswith("LIMIT 1") and run.endswith("LIMIT 1")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM sales__q1 LIMIT 90%",
        "SELECT * FROM sales__q1 LIMIT 10 PERCENT",
        "SELECT * FROM sales__q1 FETCH FIRST 5 PERCENT ROWS ONLY",
        "SELECT * FROM sales__q1 ORDER BY amount FETCH FIRST 5 ROWS WITH TIES",
    ],
)
def test_percent_and_with_ties_limits_are_rejected_not_rewritten(sql: str) -> None:
    assert code_of(sql) is SqlErrorCode.FORBIDDEN_CONSTRUCT


def test_union_limit_applies_to_whole_query() -> None:
    shown, _, _ = ok("SELECT 1 AS x UNION ALL SELECT 2", row_limit=7)
    assert shown == "SELECT 1 AS x UNION ALL SELECT 2 LIMIT 7"


def test_comments_are_dropped_from_normalised_sql() -> None:
    shown, _, _ = ok("/* hello */ SELECT region -- trailing\nFROM sales__q1")
    assert "hello" not in shown and "trailing" not in shown


def test_error_codes_are_fixed_and_carry_no_data() -> None:
    with pytest.raises(SqlRejected) as info:
        validate_sql("SELECT * FROM secret_salaries", PERMITTED, row_limit=10)
    assert info.value.code is SqlErrorCode.TABLE_NOT_PERMITTED
    assert "secret" not in str(info.value)


def test_forbidden_and_nonexistent_tables_are_indistinguishable() -> None:
    # A table that exists but is not permitted and one that does not exist at all.
    assert code_of("SELECT * FROM finance__budget") == code_of("SELECT * FROM no_such_table")


def test_empty_and_oversized_sql() -> None:
    assert code_of("") is SqlErrorCode.PARSE_ERROR
    assert code_of("SELECT 1 AS x" + " " * 5000) is SqlErrorCode.TOO_LONG
