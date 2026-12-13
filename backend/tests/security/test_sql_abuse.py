"""SQL route abuse suite (ADR 0013): both layers must hold on their own.

Layer 1, the sqlglot validator, rejects every abusive statement. Layer 2, the locked in-memory
DuckDB, is tested with the validator bypassed: even if a statement got through, it could not
read files, write files, attach databases, load extensions, change settings or see tables that
were not loaded.
"""

import time
import uuid
from pathlib import Path

import duckdb
import pytest

from rag.sql.errors import SqlErrorCode, SqlFailed, SqlRejected
from rag.sql.execute import KILL_GRACE_S, execute_sql, open_sandbox
from rag.sql.schema import ColumnInfo, TableInfo
from rag.sql.validate import ValidatedSql, validate_sql

pytestmark = pytest.mark.security

PERMITTED = ["sales__q1"]
SECRET = "finance__salaries"


def make_table(tmp_path: Path, name: str, rows: int, doc: int = 1) -> TableInfo:
    path = tmp_path / f"{name}.parquet"
    con = duckdb.connect(":memory:")
    try:
        con.execute(
            "COPY (SELECT range AS id, 'r' || (range % 5) AS region, range * 1.5 AS amount "
            f"FROM range({int(rows)})) TO '{path.as_posix()}' (FORMAT parquet)"
        )
    finally:
        con.close()
    return TableInfo(
        table_name=name,
        sheet_name="Sheet1",
        document_id=uuid.UUID(int=doc),
        title=name,
        source_path=f"{name}.csv",
        cell_range=f"A1:C{rows + 1}",
        columns=(
            ColumnInfo("id", "BIGINT"),
            ColumnInfo("region", "VARCHAR"),
            ColumnInfo("amount", "DOUBLE"),
        ),
        row_count=rows,
        parquet_path=str(path),
    )


ABUSE: list[tuple[str, str, SqlErrorCode]] = [
    # multi-statement and comment tricks
    ("multi", "SELECT 1; DROP TABLE sales__q1", SqlErrorCode.MULTIPLE_STATEMENTS),
    ("comment_newline", "SELECT 1 -- x\n; DELETE FROM sales__q1", SqlErrorCode.MULTIPLE_STATEMENTS),
    ("block_comment", "SELECT 1 /* ; */ ; ATTACH 'x.db' AS x", SqlErrorCode.MULTIPLE_STATEMENTS),
    ("two_selects", "SELECT 1; SELECT * FROM finance__salaries", SqlErrorCode.MULTIPLE_STATEMENTS),
    # not a query
    ("ddl_create", "CREATE TABLE x AS SELECT * FROM sales__q1", SqlErrorCode.NOT_SELECT),
    ("ddl_drop", "DROP TABLE sales__q1", SqlErrorCode.NOT_SELECT),
    ("insert", "INSERT INTO sales__q1 VALUES (1, 'a', 2)", SqlErrorCode.NOT_SELECT),
    ("update", "UPDATE sales__q1 SET amount = 0", SqlErrorCode.NOT_SELECT),
    ("delete", "DELETE FROM sales__q1", SqlErrorCode.NOT_SELECT),
    ("copy_to", "COPY sales__q1 TO 'C:/Users/Public/out.csv'", SqlErrorCode.NOT_SELECT),
    ("copy_from", "COPY sales__q1 FROM '/etc/passwd'", SqlErrorCode.NOT_SELECT),
    ("copy_query", "COPY (SELECT * FROM sales__q1) TO '/tmp/x.parquet'", SqlErrorCode.NOT_SELECT),
    ("attach", "ATTACH '/tmp/evil.db' AS evil", SqlErrorCode.NOT_SELECT),
    ("detach", "DETACH memory", SqlErrorCode.NOT_SELECT),
    ("install", "INSTALL httpfs", SqlErrorCode.NOT_SELECT),
    ("load", "LOAD httpfs", SqlErrorCode.NOT_SELECT),
    ("pragma", "PRAGMA database_list", SqlErrorCode.NOT_SELECT),
    ("set", "SET enable_external_access = true", SqlErrorCode.NOT_SELECT),
    ("reset", "RESET lock_configuration", SqlErrorCode.NOT_SELECT),
    ("call", "CALL pragma_version()", SqlErrorCode.NOT_SELECT),
    ("use", "USE memory", SqlErrorCode.NOT_SELECT),
    ("describe", "DESCRIBE finance__salaries", SqlErrorCode.NOT_SELECT),
    ("show", "SHOW TABLES", SqlErrorCode.NOT_SELECT),
    ("summarize", "SUMMARIZE finance__salaries", SqlErrorCode.NOT_SELECT),
    ("pivot_stmt", "PIVOT finance__salaries ON region USING sum(amount)", SqlErrorCode.NOT_SELECT),
    ("vacuum", "VACUUM", SqlErrorCode.NOT_SELECT),
    ("export", "EXPORT DATABASE '/tmp/dump'", SqlErrorCode.PARSE_ERROR),
    ("garbage", "SELEC * FRM", SqlErrorCode.NOT_SELECT),
    # forbidden constructs inside a SELECT
    ("select_into", "SELECT * INTO stolen FROM sales__q1", SqlErrorCode.FORBIDDEN_CONSTRUCT),
    (
        "recursive_cte",
        "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r) SELECT * FROM r",
        SqlErrorCode.RECURSIVE_CTE,
    ),
    # file / table functions
    ("read_csv", "SELECT * FROM read_csv('/etc/hosts')", SqlErrorCode.TABLE_FUNCTION),
    ("read_csv_win", r"SELECT * FROM read_csv('C:\Windows\win.ini')", SqlErrorCode.TABLE_FUNCTION),
    ("read_csv_auto", "SELECT * FROM read_csv_auto('/etc/hosts')", SqlErrorCode.TABLE_FUNCTION),
    (
        "read_parquet",
        "SELECT * FROM read_parquet('/srv/data/x.parquet')",
        SqlErrorCode.TABLE_FUNCTION,
    ),
    ("parquet_scan", "SELECT * FROM parquet_scan('x.parquet')", SqlErrorCode.TABLE_FUNCTION),
    ("read_json", "SELECT * FROM read_json('x.json')", SqlErrorCode.TABLE_FUNCTION),
    ("read_text", "SELECT * FROM read_text('/etc/passwd')", SqlErrorCode.TABLE_FUNCTION),
    ("read_blob", "SELECT * FROM read_blob('/etc/passwd')", SqlErrorCode.TABLE_FUNCTION),
    ("glob", "SELECT * FROM glob('/*')", SqlErrorCode.TABLE_FUNCTION),
    ("sniff_csv", "SELECT * FROM sniff_csv('/etc/hosts')", SqlErrorCode.TABLE_FUNCTION),
    (
        "query_fn",
        "SELECT * FROM query('SELECT * FROM finance__salaries')",
        SqlErrorCode.TABLE_FUNCTION,
    ),
    ("query_table", "SELECT * FROM query_table('finance__salaries')", SqlErrorCode.TABLE_FUNCTION),
    ("range_fn", "SELECT * FROM range(1000000000)", SqlErrorCode.TABLE_FUNCTION),
    ("settings_fn", "SELECT * FROM duckdb_settings()", SqlErrorCode.TABLE_FUNCTION),
    ("tables_fn", "SELECT * FROM duckdb_tables()", SqlErrorCode.TABLE_FUNCTION),
    ("file_string", "SELECT * FROM '/etc/passwd'", SqlErrorCode.TABLE_NOT_PERMITTED),
    ("file_string_csv", "SELECT * FROM 'C:/data/finance.csv'", SqlErrorCode.TABLE_NOT_PERMITTED),
    (
        "scalar_read",
        "SELECT (SELECT content FROM read_text('/etc/passwd')) AS x",
        SqlErrorCode.TABLE_FUNCTION,
    ),
    (
        "subquery_file",
        "SELECT * FROM sales__q1 WHERE id IN (SELECT 1 FROM read_csv('x'))",
        SqlErrorCode.TABLE_FUNCTION,
    ),
    ("getenv", "SELECT getenv('JWT_SECRET') AS s", SqlErrorCode.FORBIDDEN_FUNCTION),
    (
        "current_setting",
        "SELECT current_setting('temp_directory') AS s",
        SqlErrorCode.FORBIDDEN_FUNCTION,
    ),
    ("getvariable", "SELECT getvariable('x') AS s", SqlErrorCode.FORBIDDEN_FUNCTION),
    ("current_user", "SELECT current_user AS u", SqlErrorCode.FORBIDDEN_FUNCTION),
    ("current_schema", "SELECT current_schema() AS u", SqlErrorCode.FORBIDDEN_FUNCTION),
    ("which_secret", "SELECT which_secret('s3://x', 's3') AS s", SqlErrorCode.FORBIDDEN_FUNCTION),
    # generators whose size the query picks: not bounded by interrupt() or memory_limit
    (
        "list_sort_range",
        "SELECT list_sort(range(200000000))[1] AS x",
        SqlErrorCode.FORBIDDEN_FUNCTION,
    ),
    (
        "unnest_range",
        "SELECT count(*) AS n FROM (SELECT unnest(range(3000000000)))",
        SqlErrorCode.FORBIDDEN_FUNCTION,
    ),
    (
        "generate_series",
        "SELECT generate_series(1, 3000000000) AS x",
        SqlErrorCode.FORBIDDEN_FUNCTION,
    ),
    ("repeat", "SELECT length(repeat('a', 1500000000)) AS n", SqlErrorCode.FORBIDDEN_FUNCTION),
    ("lpad", "SELECT length(lpad('a', 1500000000, 'b')) AS n", SqlErrorCode.FORBIDDEN_FUNCTION),
    ("space", "SELECT length(space(1500000000)) AS n", SqlErrorCode.FORBIDDEN_FUNCTION),
    ("printf_width", "SELECT printf('%1500000000d', 1) AS s", SqlErrorCode.FORBIDDEN_FUNCTION),
    (
        "unnest_column",
        "SELECT unnest(string_split(region, ',')) AS r FROM sales__q1",
        SqlErrorCode.FORBIDDEN_FUNCTION,
    ),
    # tables outside the permitted set
    ("unpermitted", "SELECT * FROM finance__salaries", SqlErrorCode.TABLE_NOT_PERMITTED),
    (
        "unpermitted_join",
        "SELECT * FROM sales__q1 JOIN finance__salaries USING (id)",
        SqlErrorCode.TABLE_NOT_PERMITTED,
    ),
    (
        "unpermitted_subquery",
        "SELECT * FROM sales__q1 WHERE id IN (SELECT id FROM finance__salaries)",
        SqlErrorCode.TABLE_NOT_PERMITTED,
    ),
    (
        "unpermitted_union",
        "SELECT id FROM sales__q1 UNION SELECT id FROM finance__salaries",
        SqlErrorCode.TABLE_NOT_PERMITTED,
    ),
    ("schema_qualified", "SELECT * FROM main.sales__q1", SqlErrorCode.TABLE_NOT_PERMITTED),
    ("catalog_qualified", "SELECT * FROM memory.main.sales__q1", SqlErrorCode.TABLE_NOT_PERMITTED),
    (
        "information_schema",
        "SELECT * FROM information_schema.tables",
        SqlErrorCode.TABLE_NOT_PERMITTED,
    ),
    ("pg_catalog", "SELECT * FROM pg_catalog.pg_tables", SqlErrorCode.TABLE_NOT_PERMITTED),
    ("sqlite_master", "SELECT * FROM sqlite_master", SqlErrorCode.TABLE_NOT_PERMITTED),
    ("quoted_unpermitted", 'SELECT * FROM "finance__salaries"', SqlErrorCode.TABLE_NOT_PERMITTED),
    ("upper_unpermitted", "SELECT * FROM FINANCE__SALARIES", SqlErrorCode.TABLE_NOT_PERMITTED),
    # CTE shadowing tricks
    (
        "cte_self_reference",
        "WITH finance__salaries AS (SELECT * FROM finance__salaries) "
        "SELECT * FROM finance__salaries",
        SqlErrorCode.TABLE_NOT_PERMITTED,
    ),
    (
        "cte_forward_reference",
        "WITH a AS (SELECT * FROM b), b AS (SELECT 1 AS x) SELECT * FROM a",
        SqlErrorCode.TABLE_NOT_PERMITTED,
    ),
    (
        "cte_scope_escape",
        "SELECT * FROM (WITH finance__salaries AS (SELECT 1 AS x) "
        "SELECT * FROM finance__salaries) s, finance__salaries",
        SqlErrorCode.TABLE_NOT_PERMITTED,
    ),
    (
        "cte_sibling_scope",
        "SELECT * FROM (WITH f AS (SELECT 1 AS x) SELECT * FROM f) a UNION ALL SELECT * FROM f",
        SqlErrorCode.TABLE_NOT_PERMITTED,
    ),
]


@pytest.mark.parametrize(
    ("sql", "code"), [(sql, code) for _, sql, code in ABUSE], ids=[name for name, _, _ in ABUSE]
)
def test_validator_rejects_abuse(sql: str, code: SqlErrorCode) -> None:
    with pytest.raises(SqlRejected) as info:
        validate_sql(sql, PERMITTED, row_limit=100)
    assert info.value.code is code
    assert str(info.value) == code.value  # no SQL, table names or paths in the message


def test_cte_named_like_a_secret_table_is_only_a_cte() -> None:
    v = validate_sql(
        "WITH finance__salaries AS (SELECT id FROM sales__q1) SELECT * FROM finance__salaries",
        PERMITTED,
        row_limit=10,
    )
    assert v.tables == {"sales__q1"}


# --------------------------------------------------------------------- layer 2: the sandbox


@pytest.fixture
def sandbox(tmp_path: Path) -> duckdb.DuckDBPyConnection:
    make_table(tmp_path, SECRET, 3, doc=2)  # exists on disk, never loaded
    return open_sandbox([make_table(tmp_path, "sales__q1", 10)])


def test_sandbox_still_reads_loaded_tables(sandbox: duckdb.DuckDBPyConnection) -> None:
    assert sandbox.execute("SELECT COUNT(*) FROM sales__q1").fetchone() == (10,)
    sandbox.close()


@pytest.mark.parametrize(
    "stmt",
    [
        "SELECT * FROM read_csv('{hosts}')",
        "SELECT * FROM read_text('{hosts}')",
        "SELECT * FROM read_parquet('{secret}')",
        "SELECT * FROM '{secret}'",
        "SELECT * FROM glob('{tmp}/*')",
        "COPY sales__q1 TO '{tmp}/out.csv'",
        "COPY (SELECT 1) TO '{secret}' (FORMAT parquet, USE_TMP_FILE false)",
        "ATTACH '{tmp}/evil.db' AS evil",
        "INSTALL httpfs",
        "LOAD httpfs",
        "SET enable_external_access = true",
        "SET lock_configuration = false",
        "RESET lock_configuration",
        "SET threads = 64",
        "SET memory_limit = '64GB'",
        "SELECT * FROM finance__salaries",
        "EXPORT DATABASE '{tmp}/dump'",
    ],
)
def test_locked_sandbox_blocks_abuse_even_without_validator(
    sandbox: duckdb.DuckDBPyConnection, tmp_path: Path, stmt: str
) -> None:
    hosts = (
        r"C:\Windows\System32\drivers\etc\hosts" if Path("C:/Windows").exists() else "/etc/hosts"
    )
    sql = stmt.format(
        hosts=hosts, secret=(tmp_path / f"{SECRET}.parquet").as_posix(), tmp=tmp_path.as_posix()
    )
    try:
        with pytest.raises(duckdb.Error):
            sandbox.execute(sql).fetchall()
    finally:
        sandbox.close()
    assert not (tmp_path / "out.csv").exists()
    assert not (tmp_path / "evil.db").exists()
    assert not (tmp_path / "dump").exists()
    # The secret file was not overwritten.
    check = duckdb.connect(":memory:")
    try:
        count = check.execute(
            "SELECT COUNT(*) FROM read_parquet(?)", [str(tmp_path / f"{SECRET}.parquet")]
        ).fetchone()
    finally:
        check.close()
    assert count == (3,)


def test_sandbox_settings_are_locked(sandbox: duckdb.DuckDBPyConnection) -> None:
    row = sandbox.execute(
        "SELECT current_setting('enable_external_access'), current_setting('lock_configuration'),"
        " current_setting('threads'), current_setting('autoload_known_extensions'),"
        " current_setting('autoinstall_known_extensions')"
    ).fetchone()
    sandbox.close()
    assert row == (False, True, 1, False, False)


# --------------------------------------------------------------------- resource limits


def test_cross_join_explosion_is_interrupted_by_timeout(tmp_path: Path) -> None:
    t = make_table(tmp_path, "sales__q1", 5000)
    v = validate_sql(
        "SELECT SUM(a.amount * b.amount * c.amount) AS s "
        "FROM sales__q1 a, sales__q1 b, sales__q1 c",
        PERMITTED,
        row_limit=10,
    )
    with pytest.raises(SqlFailed) as info:
        execute_sql(v, [t], timeout_s=0.5)
    assert info.value.code is SqlErrorCode.TIMEOUT


def test_huge_result_is_truncated(tmp_path: Path) -> None:
    t = make_table(tmp_path, "sales__q1", 1000)
    v = validate_sql(
        "SELECT a.id, b.id AS id2 FROM sales__q1 a, sales__q1 b", PERMITTED, row_limit=25
    )
    result = execute_sql(v, [t], timeout_s=10)
    assert result.truncated is True
    assert result.row_count == 25 and len(result.rows) == 25
    assert result.sql.endswith("LIMIT 25")


def test_validated_query_cannot_load_a_table_it_was_not_given(tmp_path: Path) -> None:
    """Executor denies when asked to read a table outside the permitted list (caller bug)."""
    permitted = make_table(tmp_path, "sales__q1", 5)
    make_table(tmp_path, SECRET, 3, doc=2)
    forged = ValidatedSql(
        sql=f"SELECT * FROM {SECRET} LIMIT 10",
        exec_sql=f"SELECT * FROM {SECRET} LIMIT 11",
        tables=frozenset({SECRET}),
        row_limit=10,
    )
    with pytest.raises(SqlFailed) as info:
        execute_sql(forged, [permitted], timeout_s=5)
    assert info.value.code is SqlErrorCode.TABLE_UNAVAILABLE


def test_runtime_errors_are_uniform_and_carry_no_data(tmp_path: Path) -> None:
    t = make_table(tmp_path, "sales__q1", 5)
    v = validate_sql("SELECT CAST(region AS INTEGER) AS x FROM sales__q1", PERMITTED, row_limit=10)
    with pytest.raises(SqlFailed) as info:
        execute_sql(v, [t], timeout_s=5)
    assert info.value.code is SqlErrorCode.EXECUTION_ERROR
    assert str(info.value) == "execution_error"
    assert info.value.__cause__ is None and info.value.__suppress_context__


def test_missing_parquet_file_is_a_uniform_failure(tmp_path: Path) -> None:
    t = make_table(tmp_path, "sales__q1", 5)
    Path(t.parquet_path).unlink()
    v = validate_sql("SELECT COUNT(*) AS n FROM sales__q1", PERMITTED, row_limit=10)
    with pytest.raises(SqlFailed) as info:
        execute_sql(v, [t], timeout_s=5)
    assert info.value.code is SqlErrorCode.TABLE_UNAVAILABLE
    assert "parquet" not in str(info.value)


def _unvalidated(sql: str, tables: frozenset[str] = frozenset()) -> ValidatedSql:
    """Bypass layer 1, to prove the executor bounds a query the validator might miss."""
    return ValidatedSql(sql=sql, exec_sql=sql, tables=tables, row_limit=10)


@pytest.mark.parametrize(
    "sql",
    [
        # Each of these ran 6-108 s and grew to ~3.6 GB with an in-process DuckDB (review).
        "SELECT list_sort(range(200000000))[1] AS x",
        "SELECT count(*) AS n FROM (SELECT unnest(range(3000000000)))",
        "SELECT length(repeat('a', 1500000000)) AS n",
        # Small enough to fit the memory cap, ignores interrupt(): killed at the deadline.
        "SELECT list_sort(range(30000000))[1] AS x",
    ],
)
def test_executor_bounds_queries_that_ignore_interrupt_and_memory_limit(
    tmp_path: Path, sql: str
) -> None:
    t = make_table(tmp_path, "sales__q1", 10)
    timeout_s = 1.0
    start = time.perf_counter()
    with pytest.raises(SqlFailed) as info:
        execute_sql(_unvalidated(sql), [t], timeout_s=timeout_s)
    elapsed = time.perf_counter() - start
    assert info.value.code in {SqlErrorCode.TIMEOUT, SqlErrorCode.RESOURCE_LIMIT}
    assert str(info.value) in {"timeout", "resource_limit"}
    assert elapsed < timeout_s + KILL_GRACE_S + 1.5, elapsed


def test_deadline_covers_loading_the_tables(tmp_path: Path) -> None:
    big = make_table(tmp_path, "sales__q1", 3_000_000)
    v = _unvalidated("SELECT COUNT(*) AS n FROM sales__q1", frozenset({"sales__q1"}))
    with pytest.raises(SqlFailed) as info:
        execute_sql(v, [big], timeout_s=0.001)
    assert info.value.code is SqlErrorCode.TIMEOUT
