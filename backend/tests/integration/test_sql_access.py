"""Spreadsheet SQL route against real PostgreSQL + ingested sheets: the ACL decides what exists.

A finance-only table must be invisible to employee and HR users at every layer: not in the
schema the model sees, rejected by the validator, and not loadable by the executor. Roles are
loaded from PostgreSQL (seeded users), never passed in from a request.
"""

import uuid
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from rag.auth.roles import Role
from rag.config import Settings
from rag.db.models import Document, User
from rag.ingest.service import IngestionService
from rag.providers.llm import ChatMessage, LLMResult, StreamState
from rag.sql.errors import NoAnswerableTables, SqlErrorCode, SqlFailed, SqlRejected
from rag.sql.execute import execute_sql
from rag.sql.schema import describe_schema, load_samples, permitted_tables
from rag.sql.service import run_sql_question
from rag.sql.support import unsupported_numbers
from rag.sql.validate import ValidatedSql, validate_sql
from rag.telemetry.timings import Timings

pytestmark = [pytest.mark.integration, pytest.mark.security]

FINANCE_TABLE = "spend__spend"
HR_TABLES = {"bands__bands", "bands__notes"}


class ScriptedLLM:
    model = "scripted"

    def __init__(self, sql: str) -> None:
        self.sql = sql
        self.prompts: list[str] = []

    def complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int | None = None,
        json_schema: dict[str, Any] | None = None,
    ) -> LLMResult:
        self.prompts.append("\n".join(m.content for m in messages))
        return LLMResult(f'{{"sql": "{self.sql}"}}', self.model, 10, 5, 1.0)

    def stream(
        self, messages: Sequence[ChatMessage], state: StreamState, *, max_tokens: int | None = None
    ) -> Iterator[str]:
        raise NotImplementedError


def roles_of(session: Session, email: str) -> frozenset[Role]:
    user = session.scalar(select(User).where(User.email == email))
    assert user is not None
    return user.roles


@pytest.fixture
def ingested(service: IngestionService, mini_corpus: Path, db_session: Session) -> Session:
    report = service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")
    assert {o.source_path: o.status for o in report.outcomes}["finance/spend.csv"] == "ingested"
    db_session.expire_all()
    return db_session


@pytest.mark.parametrize("email", ["emma@corp.example", "henry@corp.example"])
def test_finance_table_is_invisible_to_non_finance_users(
    ingested: Session, email: str, test_settings: Settings
) -> None:
    roles = roles_of(ingested, email)
    tables = permitted_tables(ingested, roles)
    names = {t.table_name for t in tables}

    # 1. Not in the schema.
    assert FINANCE_TABLE not in names
    schema_text = describe_schema(tables, samples=load_samples(tables))
    assert "spend" not in schema_text.lower()

    # 2. Rejected by the validator, exactly like a table that does not exist.
    with pytest.raises(SqlRejected) as forbidden:
        validate_sql(f"SELECT SUM(amount) FROM {FINANCE_TABLE}", names, row_limit=50)
    with pytest.raises(SqlRejected) as missing:
        validate_sql("SELECT SUM(amount) FROM no_such_table", names, row_limit=50)
    assert forbidden.value.code is missing.value.code is SqlErrorCode.TABLE_NOT_PERMITTED
    assert str(forbidden.value) == str(missing.value)

    # 3. Not loadable even if a forged validated query names it.
    forged = ValidatedSql(
        sql=f"SELECT * FROM {FINANCE_TABLE} LIMIT 50",
        exec_sql=f"SELECT * FROM {FINANCE_TABLE} LIMIT 51",
        tables=frozenset({FINANCE_TABLE}),
        row_limit=50,
    )
    with pytest.raises(SqlFailed):
        execute_sql(forged, tables, timeout_s=test_settings.sql_timeout_s)

    # 4. End to end: the model is never shown it and its SQL is rejected.
    llm = ScriptedLLM(f"SELECT SUM(amount) AS total FROM {FINANCE_TABLE}")
    if not tables:
        with pytest.raises(NoAnswerableTables):
            run_sql_question(ingested, roles, llm, "Total spend?", test_settings)
        assert llm.prompts == []  # no permitted tables: the model is not even called
    else:
        with pytest.raises(SqlRejected) as e2e:
            run_sql_question(ingested, roles, llm, "Total spend?", test_settings)
        assert e2e.value.code is SqlErrorCode.TABLE_NOT_PERMITTED
        assert all(FINANCE_TABLE not in p and "finance/spend" not in p for p in llm.prompts)


def test_employee_sees_no_tables_and_hr_sees_only_hr(ingested: Session) -> None:
    assert permitted_tables(ingested, roles_of(ingested, "emma@corp.example")) == []
    hr = permitted_tables(ingested, roles_of(ingested, "henry@corp.example"))
    assert {t.table_name for t in hr} == HR_TABLES


def test_finance_user_gets_grounded_result_with_sources(
    ingested: Session, test_settings: Settings
) -> None:
    roles = roles_of(ingested, "fiona@corp.example")
    llm = ScriptedLLM(f"SELECT SUM(amount) AS total, COUNT(*) AS n FROM {FINANCE_TABLE}")
    timings = Timings(request_id=uuid.uuid4())
    out = run_sql_question(ingested, roles, llm, "Total spend?", test_settings, timings)

    # spend.csv: amounts 100..700 -> 2800 over 7 rows
    assert out.result.columns == ["total", "n"]
    assert out.result.rows == [[2800, 7]]
    assert out.result.truncated is False
    assert out.result.sql.endswith(f"LIMIT {test_settings.sql_row_limit}")
    [source] = out.result.sources
    assert source.table_name == FINANCE_TABLE
    assert source.source_path == "finance/spend.csv"
    assert source.cell_range == "A1:C8"
    assert {r.stage for r in timings.records} >= {"sql_plan", "sql_validate", "sql_execute"}
    assert "TABLE spend__spend" in llm.prompts[0]
    assert unsupported_numbers("Total spend is 2,800 across 7 vendors.", out.result) == []
    assert unsupported_numbers("Total spend is 3,100.", out.result) == ["3,100"]


def test_revoked_or_inactive_documents_drop_out(ingested: Session) -> None:
    roles = roles_of(ingested, "fiona@corp.example")
    assert FINANCE_TABLE in {t.table_name for t in permitted_tables(ingested, roles)}
    doc = ingested.scalar(select(Document).where(Document.source_path == "finance/spend.csv"))
    assert doc is not None
    doc.status = "superseded"
    ingested.commit()
    assert permitted_tables(ingested, roles) == []
