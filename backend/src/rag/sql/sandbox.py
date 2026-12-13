"""The locked in-memory DuckDB, and the worker process that runs one query in it (ADR 0013).

`execute.py` starts `python -I -m rag.sql.sandbox` once per query, sends one JSON request on
stdin and reads one JSON reply from stdout. The worker:

1. caps itself with OS limits before reading the request: on Windows a job object with a
   per-process memory limit, a CPU-time limit and no child processes; elsewhere RLIMIT_AS and
   RLIMIT_CPU. DuckDB's own `memory_limit` does not cover every allocation (large lists from
   `range`/`unnest`, long strings from `repeat`), so this is the hard memory bound;
2. connects to ':memory:' (extension autoload/autoinstall off, one thread, `memory_limit`, no
   temp directory) and starts the soft deadline: a timer that calls `interrupt()`;
3. copies the permitted tables from their server-side Parquet files into in-memory tables,
   then SET enable_external_access=false and SET lock_configuration=true;
4. runs the query and fetches at most `max_rows` rows.

The parent kills the worker if it has not answered by the timeout plus a grace period, so a
query that ignores `interrupt()` (DuckDB only checks it between operators) still ends on time.

Views over the Parquet files are not used: in DuckDB 2.0.1 a view's reads are blocked once
external access is off, and whitelisting the files with `allowed_paths` also lets a query
overwrite them with COPY ... TO (verified empirically; see the ADR).

Nothing here may write to stdout except the reply, and the reply carries only fixed error codes
or result cells; stderr is discarded by the parent.
"""

import datetime as dt
import decimal
import json
import math
import sys
import threading
from collections.abc import Sequence
from typing import Any, Protocol

import duckdb

from rag.sql.errors import SqlErrorCode, SqlFailed

DEFAULT_MEMORY_LIMIT = "512MB"  # DuckDB buffer manager limit (soft)
DEFAULT_THREADS = 1
# Hard OS cap on the worker process (committed memory on Windows, address space elsewhere).
# Python + DuckDB need roughly 100 MB committed on their own; address space needs more headroom.
PROCESS_MEMORY_BYTES = 1024 * 1024 * 1024
ADDRESS_SPACE_BYTES = 3 * 1024 * 1024 * 1024
MAX_CELL_CHARS = 500

JsonValue = str | int | float | bool | None


class SandboxTable(Protocol):
    @property
    def table_name(self) -> str: ...

    @property
    def parquet_path(self) -> str: ...


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def jsonable(value: Any) -> JsonValue:
    if value is None or isinstance(value, bool | int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, dt.date | dt.datetime | dt.time):
        return value.isoformat()
    text = str(value)
    return text if len(text) <= MAX_CELL_CHARS else text[: MAX_CELL_CHARS - 1] + "…"


def connect_sandbox(
    *, memory_limit: str = DEFAULT_MEMORY_LIMIT, threads: int = DEFAULT_THREADS
) -> duckdb.DuckDBPyConnection:
    return duckdb.connect(
        ":memory:",
        config={
            "autoinstall_known_extensions": False,
            "autoload_known_extensions": False,
            "allow_community_extensions": False,
            "threads": threads,
            "memory_limit": memory_limit,
            "temp_directory": "",
        },
    )


def load_and_lock(con: duckdb.DuckDBPyConnection, tables: Sequence[SandboxTable]) -> None:
    """Copy `tables` into memory, then turn off external access and lock the configuration."""
    for t in tables:
        if not t.parquet_path:
            raise SqlFailed(SqlErrorCode.TABLE_UNAVAILABLE)
        try:
            con.execute(
                f"CREATE TABLE {_quote_ident(t.table_name)} AS "  # noqa: S608 - server-side name
                "SELECT * FROM read_parquet(?)",
                [t.parquet_path],
            )
        except duckdb.Error:
            raise SqlFailed(SqlErrorCode.TABLE_UNAVAILABLE) from None
    con.execute("SET enable_external_access = false")
    con.execute("SET lock_configuration = true")
    locked = con.execute(
        "SELECT current_setting('enable_external_access'), current_setting('lock_configuration')"
    ).fetchone()
    if locked != (False, True):
        raise SqlFailed(SqlErrorCode.SANDBOX_FAILED)


def open_sandbox(
    tables: Sequence[SandboxTable],
    *,
    memory_limit: str = DEFAULT_MEMORY_LIMIT,
    threads: int = DEFAULT_THREADS,
) -> duckdb.DuckDBPyConnection:
    """In-memory DuckDB holding exactly `tables`, with external access off and config locked."""
    con = connect_sandbox(memory_limit=memory_limit, threads=threads)
    try:
        load_and_lock(con, tables)
    except BaseException:
        con.close()
        raise
    return con


# ----------------------------------------------------------------------------- OS limits

_job_handle: int | None = None  # kept open for the life of the worker


def apply_os_limits(*, memory_bytes: int, cpu_seconds: int) -> None:
    """Cap this process's memory and CPU time; raise if the cap cannot be applied."""
    if sys.platform == "win32":
        _limit_windows(memory_bytes, cpu_seconds)
    else:
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (ADDRESS_SPACE_BYTES, ADDRESS_SPACE_BYTES))
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds + 1))


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _IoCounters(ctypes.Structure):
        _fields_ = [
            (name, ctypes.c_ulonglong)
            for name in (
                "ReadOperationCount",
                "WriteOperationCount",
                "OtherOperationCount",
                "ReadTransferCount",
                "WriteTransferCount",
                "OtherTransferCount",
            )
        ]

    class _BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimits),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _LIMIT_PROCESS_TIME = 0x2
    _LIMIT_ACTIVE_PROCESS = 0x8
    _LIMIT_PROCESS_MEMORY = 0x100
    _LIMIT_DIE_ON_UNHANDLED_EXCEPTION = 0x400
    _LIMIT_KILL_ON_JOB_CLOSE = 0x2000

    def _limit_windows(memory_bytes: int, cpu_seconds: int) -> None:
        global _job_handle
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
        ]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            raise OSError(ctypes.get_last_error(), "CreateJobObjectW failed")
        info = _ExtendedLimits()
        info.BasicLimitInformation.LimitFlags = (
            _LIMIT_PROCESS_MEMORY
            | _LIMIT_PROCESS_TIME
            | _LIMIT_ACTIVE_PROCESS
            | _LIMIT_DIE_ON_UNHANDLED_EXCEPTION
            | _LIMIT_KILL_ON_JOB_CLOSE
        )
        info.BasicLimitInformation.PerProcessUserTimeLimit = cpu_seconds * 10_000_000  # 100 ns
        info.BasicLimitInformation.ActiveProcessLimit = 1
        info.ProcessMemoryLimit = memory_bytes
        if not kernel32.SetInformationJobObject(
            job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)
        ):
            raise OSError(ctypes.get_last_error(), "SetInformationJobObject failed")
        if not kernel32.AssignProcessToJobObject(job, kernel32.GetCurrentProcess()):
            raise OSError(ctypes.get_last_error(), "AssignProcessToJobObject failed")
        _job_handle = int(job)


# ----------------------------------------------------------------------------- worker


def run_request(request: dict[str, Any]) -> dict[str, Any]:
    """Run one query under a soft deadline. Returns the reply (never raises SqlFailed)."""
    tables = [_Table(str(t["table_name"]), str(t["parquet_path"])) for t in request["tables"]]
    max_rows = int(request["max_rows"])
    con = connect_sandbox(
        memory_limit=str(request["memory_limit"]), threads=int(request["threads"])
    )
    timed_out = threading.Event()

    def _interrupt() -> None:
        timed_out.set()
        con.interrupt()

    # The deadline covers loading the tables as well as the query.
    timer = threading.Timer(float(request["timeout_s"]), _interrupt)
    timer.daemon = True
    timer.start()
    try:
        try:
            load_and_lock(con, tables)
            cursor = con.execute(str(request["sql"]))
            columns = [str(d[0]) for d in cursor.description or []]
            raw = cursor.fetchmany(max_rows)
        except SqlFailed as exc:
            code = SqlErrorCode.TIMEOUT if timed_out.is_set() else exc.code
            return {"ok": False, "code": code.value}
        except duckdb.OutOfMemoryException:
            return {"ok": False, "code": SqlErrorCode.RESOURCE_LIMIT.value}
        except (duckdb.Error, MemoryError) as exc:
            if timed_out.is_set() or isinstance(exc, duckdb.InterruptException):
                return {"ok": False, "code": SqlErrorCode.TIMEOUT.value}
            if isinstance(exc, MemoryError):
                return {"ok": False, "code": SqlErrorCode.RESOURCE_LIMIT.value}
            return {"ok": False, "code": SqlErrorCode.EXECUTION_ERROR.value}
    finally:
        # Wait for a running interrupt() before closing, so the two never race.
        timer.cancel()
        timer.join()
        con.close()
    return {"ok": True, "columns": columns, "rows": [[jsonable(v) for v in row] for row in raw]}


class _Table:
    __slots__ = ("parquet_path", "table_name")

    def __init__(self, table_name: str, parquet_path: str) -> None:
        self.table_name = table_name
        self.parquet_path = parquet_path


def main() -> int:
    try:
        apply_os_limits(
            memory_bytes=int(sys.argv[1]) if len(sys.argv) > 1 else PROCESS_MEMORY_BYTES,
            cpu_seconds=int(sys.argv[2]) if len(sys.argv) > 2 else 30,
        )
    except (OSError, ValueError):
        reply: dict[str, Any] = {"ok": False, "code": SqlErrorCode.SANDBOX_FAILED.value}
    else:
        try:
            reply = run_request(json.loads(sys.stdin.read()))
        except (KeyError, TypeError, ValueError):
            reply = {"ok": False, "code": SqlErrorCode.SANDBOX_FAILED.value}
    sys.stdout.write(json.dumps(reply, ensure_ascii=True))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
