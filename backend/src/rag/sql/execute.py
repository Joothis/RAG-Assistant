"""Run a validated query in a locked in-memory DuckDB inside a capped worker process (ADR 0013).

Per request a fresh worker (`python -I -m rag.sql.sandbox`) is started with an OS memory cap and
CPU-time cap. It loads only the permitted tables the query reads (Parquet paths come from
PostgreSQL, never from the model), disables external access, locks the configuration and runs
the query under a soft deadline (`interrupt()`). The parent kills the worker if no reply has
arrived by `timeout_s + KILL_GRACE_S`, because DuckDB only checks `interrupt()` between operators
and its `memory_limit` does not cover every allocation. See `rag.sql.sandbox`.
"""

import json
import math
import subprocess
import sys
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from rag.log import get_logger
from rag.sql.errors import SqlErrorCode, SqlFailed
from rag.sql.sandbox import (
    DEFAULT_MEMORY_LIMIT,
    DEFAULT_THREADS,
    PROCESS_MEMORY_BYTES,
    JsonValue,
    open_sandbox,
)
from rag.sql.schema import TableInfo
from rag.sql.validate import ValidatedSql

__all__ = ["SqlResult", "SqlSource", "execute_sql", "open_sandbox"]

log = get_logger(__name__)

# Worker start-up (interpreter + duckdb import) plus the time a soft interrupt may take to land.
KILL_GRACE_S = 3.0
_MAX_REPLY_BYTES = 32 * 1024 * 1024
_CREATIONFLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass(frozen=True, slots=True)
class SqlSource:
    """Citation for an analytics answer: the sheet table the numbers came from."""

    document_id: uuid.UUID
    title: str
    source_path: str
    sheet_name: str
    table_name: str
    cell_range: str


@dataclass(frozen=True, slots=True)
class SqlResult:
    sql: str
    columns: list[str]
    rows: list[list[JsonValue]]
    row_count: int  # rows returned (after truncation)
    truncated: bool
    sources: list[SqlSource] = field(default_factory=list)
    duration_ms: float = 0.0


def _run_worker(request: dict[str, Any], *, timeout_s: float, memory_bytes: int) -> Any:
    """Start the worker, send `request`, return its decoded reply. Kills it at the deadline."""
    cpu_seconds = max(1, math.ceil(timeout_s + KILL_GRACE_S))
    proc = subprocess.Popen(  # noqa: S603 - fixed argv, our own interpreter and module
        [
            sys.executable,
            "-I",
            "-m",
            "rag.sql.sandbox",
            str(memory_bytes),
            str(cpu_seconds),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,  # may echo SQL or data in a traceback: never kept
        creationflags=_CREATIONFLAGS,
    )
    try:
        out, _ = proc.communicate(
            json.dumps(request).encode("utf-8"), timeout=timeout_s + KILL_GRACE_S
        )
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise SqlFailed(SqlErrorCode.TIMEOUT) from None
    except BaseException:
        proc.kill()
        proc.communicate()
        raise
    if not out or len(out) > _MAX_REPLY_BYTES:
        # Killed by the OS cap (memory or CPU time) or crashed before replying.
        log.info("sql_worker_no_reply", returncode=proc.returncode)
        raise SqlFailed(SqlErrorCode.RESOURCE_LIMIT)
    try:
        return json.loads(out)
    except ValueError:
        raise SqlFailed(SqlErrorCode.SANDBOX_FAILED) from None


def execute_sql(
    validated: ValidatedSql,
    tables: Sequence[TableInfo],
    *,
    timeout_s: float,
    memory_limit: str = DEFAULT_MEMORY_LIMIT,
    threads: int = DEFAULT_THREADS,
    process_memory_bytes: int = PROCESS_MEMORY_BYTES,
) -> SqlResult:
    """Run `validated` over the permitted `tables` it reads. Raises `SqlFailed` on any error."""
    by_name = {t.table_name.lower(): t for t in tables}
    needed = [by_name[name] for name in sorted(validated.tables) if name in by_name]
    if len(needed) != len(validated.tables):
        # The validator only passes permitted names; anything else is a caller bug. Deny.
        raise SqlFailed(SqlErrorCode.TABLE_UNAVAILABLE)
    if any(not t.parquet_path for t in needed):
        raise SqlFailed(SqlErrorCode.TABLE_UNAVAILABLE)

    start = time.perf_counter()
    request = {
        "tables": [{"table_name": t.table_name, "parquet_path": t.parquet_path} for t in needed],
        "sql": validated.exec_sql,
        "max_rows": validated.row_limit + 1,
        "timeout_s": timeout_s,
        "memory_limit": memory_limit,
        "threads": threads,
    }
    try:
        reply = _run_worker(request, timeout_s=timeout_s, memory_bytes=process_memory_bytes)
        if not isinstance(reply, dict):
            raise SqlFailed(SqlErrorCode.SANDBOX_FAILED)
        if not reply.get("ok"):
            try:
                code = SqlErrorCode(str(reply.get("code")))
            except ValueError:
                code = SqlErrorCode.SANDBOX_FAILED
            raise SqlFailed(code) from None
        columns = [str(c) for c in reply["columns"]]
        raw: list[list[JsonValue]] = reply["rows"]
    except SqlFailed as exc:
        log.info(
            "sql_execute_failed",
            code=exc.code.value,
            duration_ms=round((time.perf_counter() - start) * 1000, 1),
        )
        raise
    except (KeyError, TypeError):
        log.info("sql_execute_failed", code=SqlErrorCode.SANDBOX_FAILED.value)
        raise SqlFailed(SqlErrorCode.SANDBOX_FAILED) from None

    truncated = len(raw) > validated.row_limit
    rows = raw[: validated.row_limit]
    duration_ms = (time.perf_counter() - start) * 1000
    sources = [
        SqlSource(
            document_id=t.document_id,
            title=t.title,
            source_path=t.source_path,
            sheet_name=t.sheet_name,
            table_name=t.table_name,
            cell_range=t.cell_range,
        )
        for t in needed
    ]
    log.info(
        "sql_executed",
        tables=[t.table_name for t in needed],
        row_count=len(rows),
        truncated=truncated,
        duration_ms=round(duration_ms, 1),
    )
    return SqlResult(
        sql=validated.sql,
        columns=columns,
        rows=rows,
        row_count=len(rows),
        truncated=truncated,
        sources=sources,
        duration_ms=duration_ms,
    )
