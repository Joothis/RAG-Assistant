"""Static validation of model-written SQL with sqlglot (DuckDB dialect), ADR 0013.

Allow-list rules: exactly one statement, a query (SELECT, WITH ... SELECT, set operations of
SELECTs), every table reference is either a permitted sheet table or a CTE visible at that point,
no table functions, no file/network/settings functions, a bounded LIMIT. The SQL that runs is
the one sqlglot regenerates (comments dropped), not the model's raw text, so the parser and the
engine see the same statement.

This is the first layer only. The executor additionally loads nothing but permitted tables into
an in-memory DuckDB and locks it with external access disabled before running the query.
"""

import logging
from collections.abc import Collection
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from rag.sql.errors import SqlErrorCode, SqlRejected

# sqlglot logs unsupported statements with their text; model SQL must not reach the logs.
logging.getLogger("sqlglot").setLevel(logging.ERROR)

MAX_SQL_CHARS = 4000

# Statement or clause types that must not appear anywhere in the tree.
_FORBIDDEN_NODES: tuple[type[exp.Expr], ...] = (
    exp.DDL,
    exp.DML,
    exp.Create,
    exp.Drop,
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Into,
    exp.Command,
    exp.Pragma,
    exp.Copy,
    exp.Attach,
    exp.Detach,
    exp.Install,
    exp.Set,
    exp.Use,
    exp.Describe,
    exp.Show,
    exp.Summarize,
    exp.Export,
    exp.Transaction,
    exp.Commit,
    exp.Rollback,
    exp.Merge,
    exp.Alter,
    exp.Analyze,
    exp.Grant,
    exp.Revoke,
    exp.Kill,
    exp.LoadData,
    exp.Refresh,
    exp.Cache,
    exp.Uncache,
)

# Typed sqlglot functions that read files, build tables, or expose session/environment state.
_FORBIDDEN_FUNCS: frozenset[str] = frozenset(
    {
        "ReadCSV",
        "ReadParquet",
        "ToFile",
        "GenerateTable",
        "JSONTable",
        "XMLTable",
        "SplitToTable",
        "StrtokSplitToTable",
        "SessionUser",
    }
)
# Functions whose output size is set by an argument rather than by the data: `range(3e9)`,
# `unnest(range(..))`, `repeat('a', 1.5e9)`, `lpad`, `space`, `printf('%1000000000d', ..)`.
# DuckDB does not check `interrupt()` inside them and does not count their lists against
# `memory_limit`; the worker's OS caps still bound them (ADR 0013), this rejects them up front.
_GENERATORS: tuple[type[exp.Expr], ...] = (
    exp.GenerateSeries,
    exp.GenerateDateArray,
    exp.GenerateTimestampArray,
    exp.Explode,
    exp.ExplodeOuter,
    exp.Inline,
    exp.Unnest,
    exp.Repeat,
    exp.Pad,
    exp.Space,
    exp.Format,
)
_ALLOWED_CURRENT = frozenset({"CurrentDate", "CurrentTime", "CurrentTimestamp", "CurrentDatetime"})

# Functions sqlglot does not model (parsed as Anonymous) are denied unless listed here. These are
# pure scalar/aggregate DuckDB functions. Anything that reads files or settings (read_*, glob,
# getenv, current_setting, getvariable, duckdb_*, query, ...) is absent on purpose.
_SAFE_ANONYMOUS: frozenset[str] = frozenset(
    {
        "date_part",
        "datepart",
        "date_add",
        "date_sub",
        "dayofmonth",
        "dayofyear",
        "isodow",
        "isoyear",
        "yearweek",
        "epoch_ms",
        "now",
        "sum_if",
        "avg_if",
        "fsum",
        "favg",
        "product",
        "histogram",
        "entropy",
        "kurtosis",
        "skewness",
        "mad",
        "geomean",
        "strlen",
        "strip_accents",
        "trunc",
        "round_even",
        "even",
        "list_sort",
        "array_length",
        "len",
        "nullif",
        "to_date",
    }
)


@dataclass(frozen=True, slots=True)
class ValidatedSql:
    sql: str  # normalised, LIMIT <= row_limit: what is shown to the user and stored in audit
    exec_sql: str  # same query with LIMIT up to row_limit + 1, to detect truncation
    tables: frozenset[str]  # permitted tables the query reads (lower-case)
    row_limit: int


def _reject(code: SqlErrorCode) -> SqlRejected:
    return SqlRejected(code)


def _visible_ctes(table: exp.Table) -> set[str]:
    """CTE names a table reference can resolve to, following SQL scoping.

    Inside the body of the i-th CTE of a WITH only CTEs 0..i-1 are visible (a non-recursive CTE
    cannot see itself or later ones, so `WITH t AS (SELECT * FROM t)` reads the real table `t`).
    In the main query of a WITH all of its CTEs are visible.
    """
    visible: set[str] = set()
    prev: exp.Expr = table
    node = table.parent
    while node is not None:
        if isinstance(node, exp.With) and isinstance(prev, exp.CTE):
            ctes = list(node.expressions)
            idx = next((i for i, c in enumerate(ctes) if c is prev), len(ctes))
            visible.update(c.alias_or_name.lower() for c in ctes[:idx])
        elif isinstance(node, exp.Query):
            with_ = node.args.get("with_") or node.args.get("with")
            if isinstance(with_, exp.With) and prev is not with_:
                visible.update(c.alias_or_name.lower() for c in with_.expressions)
        prev, node = node, node.parent
    return visible


def _int_literal(node: exp.Expr | None) -> int | None:
    if isinstance(node, exp.Literal) and not node.is_string:
        try:
            return int(str(node.this))
        except ValueError:
            return None
    return None


def _existing_limit(query: exp.Query) -> int | None:
    """Row count of the query's own LIMIT n / FETCH FIRST n, None if it has none.

    PERCENT and WITH TIES cannot be expressed as a plain row cap, so they are rejected rather
    than silently rewritten into a different query.
    """
    limit = query.args.get("limit")
    if not isinstance(limit, exp.Limit | exp.Fetch):
        return None
    options = limit.args.get("limit_options")
    if options is not None and (options.args.get("percent") or options.args.get("with_ties")):
        raise _reject(SqlErrorCode.FORBIDDEN_CONSTRUCT)
    count = limit.args.get("expression" if isinstance(limit, exp.Limit) else "count")
    if isinstance(limit, exp.Fetch) and count is None:
        return 1  # FETCH FIRST ROW ONLY
    return _int_literal(count)


def validate_sql(sql: str, permitted_tables: Collection[str], *, row_limit: int) -> ValidatedSql:
    """Return the normalised query or raise `SqlRejected` with a fixed code (never data)."""
    if not sql or len(sql) > MAX_SQL_CHARS:
        raise _reject(SqlErrorCode.TOO_LONG if sql else SqlErrorCode.PARSE_ERROR)
    try:
        statements = [s for s in sqlglot.parse(sql, read="duckdb") if s is not None]
    except SqlglotError:
        raise _reject(SqlErrorCode.PARSE_ERROR) from None
    except RecursionError:
        raise _reject(SqlErrorCode.PARSE_ERROR) from None
    if len(statements) != 1:
        raise _reject(SqlErrorCode.MULTIPLE_STATEMENTS if statements else SqlErrorCode.PARSE_ERROR)
    root = statements[0]
    if not isinstance(root, exp.Select | exp.SetOperation):
        raise _reject(SqlErrorCode.NOT_SELECT)

    permitted = {t.lower() for t in permitted_tables}
    used: set[str] = set()
    for node in root.walk():
        if isinstance(node, _FORBIDDEN_NODES):
            raise _reject(SqlErrorCode.FORBIDDEN_CONSTRUCT)
        if isinstance(node, exp.With) and node.args.get("recursive"):
            raise _reject(SqlErrorCode.RECURSIVE_CTE)
        if isinstance(node, _GENERATORS):
            raise _reject(SqlErrorCode.FORBIDDEN_FUNCTION)
        if isinstance(node, exp.Anonymous):
            if str(node.name).lower() not in _SAFE_ANONYMOUS:
                raise _reject(SqlErrorCode.FORBIDDEN_FUNCTION)
        elif isinstance(node, exp.Func):
            cls = type(node).__name__
            if cls in _FORBIDDEN_FUNCS or (
                cls.startswith("Current") and cls not in _ALLOWED_CURRENT
            ):
                raise _reject(SqlErrorCode.FORBIDDEN_FUNCTION)
        if isinstance(node, exp.Table):
            if not isinstance(node.this, exp.Identifier):
                raise _reject(SqlErrorCode.TABLE_FUNCTION)
            if node.args.get("db") or node.args.get("catalog"):
                raise _reject(SqlErrorCode.TABLE_NOT_PERMITTED)
            name = node.name.lower()
            if name in _visible_ctes(node):
                continue
            if name not in permitted:
                raise _reject(SqlErrorCode.TABLE_NOT_PERMITTED)
            used.add(name)

    existing = _existing_limit(root)
    shown_limit = row_limit if existing is None else min(existing, row_limit)
    exec_limit = row_limit + 1 if existing is None or existing > row_limit else existing
    try:
        shown = root.copy().limit(shown_limit).sql(dialect="duckdb", comments=False)
        to_run = root.copy().limit(exec_limit).sql(dialect="duckdb", comments=False)
    except SqlglotError:
        raise _reject(SqlErrorCode.PARSE_ERROR) from None
    return ValidatedSql(sql=shown, exec_sql=to_run, tables=frozenset(used), row_limit=row_limit)
