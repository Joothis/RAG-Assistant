"""The spreadsheet SQL route end to end: permitted schema -> plan -> validate -> execute.

The graph calls `run_sql_question` and maps `SqlError.reason` to the user message. The error code
goes to the audit log; the user only ever sees the generic message for the reason.
"""

import uuid
from collections.abc import Collection
from dataclasses import dataclass

from sqlalchemy.orm import Session

from rag.auth.roles import Role
from rag.config import Settings
from rag.log import get_logger
from rag.providers.llm import LLM
from rag.sql.errors import NoAnswerableTables, SqlError, SqlErrorCode
from rag.sql.execute import SqlResult, execute_sql
from rag.sql.plan import SqlPlan, plan_sql
from rag.sql.schema import TableInfo, load_samples, permitted_tables
from rag.sql.validate import validate_sql
from rag.telemetry.timings import Timings

log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class SqlAnswerInput:
    plan: SqlPlan
    result: SqlResult


def run_sql_question(
    session: Session,
    roles: Collection[Role],
    llm: LLM,
    question: str,
    settings: Settings,
    timings: Timings | None = None,
    *,
    tables: list[TableInfo] | None = None,
    with_samples: bool = True,
) -> SqlAnswerInput:
    """Raises a `SqlError` subclass (or `LLMError`) on failure; never returns partial data."""
    timings = timings or Timings(request_id=uuid.uuid4())
    with timings.stage("sql_schema"):
        permitted = tables if tables is not None else permitted_tables(session, roles)
        if not permitted:
            raise NoAnswerableTables(SqlErrorCode.NO_PERMITTED_TABLES)
        samples = load_samples(permitted) if with_samples else None
    with timings.stage("sql_plan") as rec:
        try:
            plan = plan_sql(
                llm, question, permitted, row_limit=settings.sql_row_limit, samples=samples
            )
        except SqlError as exc:
            if exc.usage is not None:  # the model answered, but unusably: still count the call
                rec.tokens_in, rec.tokens_out = exc.usage.tokens_in, exc.usage.tokens_out
                rec.model = exc.usage.model
            raise
        rec.tokens_in, rec.tokens_out, rec.model = plan.tokens_in, plan.tokens_out, plan.model
    with timings.stage("sql_validate"):
        validated = validate_sql(
            plan.sql, [t.table_name for t in permitted], row_limit=settings.sql_row_limit
        )
    with timings.stage("sql_execute"):
        result = execute_sql(validated, permitted, timeout_s=settings.sql_timeout_s)
    log.info(
        "sql_route_done",
        request_id=str(timings.request_id),
        tables=sorted(validated.tables),
        row_count=result.row_count,
        truncated=result.truncated,
    )
    return SqlAnswerInput(plan=plan, result=result)
