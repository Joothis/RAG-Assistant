"""Uniform error types for the spreadsheet SQL route (ADR 0013).

Every failure carries a fixed internal `code` (for the audit log and tests) and a user-facing
`reason` from `rag.guards.codes`. Messages never contain SQL, table names, file paths or cell
values, so an error cannot reveal whether a forbidden table exists.
"""

from dataclasses import dataclass
from enum import StrEnum

from rag.guards.codes import Reason


class SqlErrorCode(StrEnum):
    NO_PERMITTED_TABLES = "no_permitted_tables"
    NO_QUERY = "no_query"  # the planner said the tables cannot answer the question
    PLAN_UNPARSEABLE = "plan_unparseable"
    TOO_LONG = "too_long"
    PARSE_ERROR = "parse_error"
    MULTIPLE_STATEMENTS = "multiple_statements"
    NOT_SELECT = "not_select"
    FORBIDDEN_CONSTRUCT = "forbidden_construct"
    FORBIDDEN_FUNCTION = "forbidden_function"
    TABLE_FUNCTION = "table_function"
    TABLE_NOT_PERMITTED = "table_not_permitted"  # forbidden and nonexistent alike
    RECURSIVE_CTE = "recursive_cte"
    TIMEOUT = "timeout"
    RESOURCE_LIMIT = "resource_limit"  # memory cap hit, or the worker died
    TABLE_UNAVAILABLE = "table_unavailable"
    SANDBOX_FAILED = "sandbox_failed"
    EXECUTION_ERROR = "execution_error"


@dataclass(frozen=True, slots=True)
class LlmUsage:
    """Cost of the planner call, kept on a planner error so failed plans are still accounted."""

    tokens_in: int
    tokens_out: int
    model: str


class SqlError(Exception):
    reason: Reason = Reason.SQL_ERROR

    def __init__(self, code: SqlErrorCode, *, usage: LlmUsage | None = None) -> None:
        super().__init__(code.value)
        self.code = code
        self.usage = usage


class SqlRejected(SqlError):  # noqa: N818 - name fixed by the track contract
    """The query was not built or not allowed to run (planner or validator)."""

    reason = Reason.SQL_REJECTED


class NoAnswerableTables(SqlRejected):
    """No permitted table can answer: same user message whether tables are forbidden or absent."""

    reason = Reason.SQL_NO_PERMITTED_TABLES


class SqlFailed(SqlError):  # noqa: N818 - name fixed by the track contract
    """A validated query failed while running (timeout, memory limit, type error, missing file)."""

    reason = Reason.SQL_ERROR
