# 0013 — Spreadsheet analytics: model-written SQL, validated, run in a locked in-memory DuckDB

Status: accepted (2026-12-13)

## Context
Aggregation questions over spreadsheets ("total revenue per region") need real computation, not
retrieval. Ingestion stores every sheet as a Parquet file and a `sheet_tables` row (ADR 0008).
The chat model writes the SQL, so the SQL is untrusted: it can be wrong, or steered by a prompt
injection in the question or in sheet contents. The access rule (`rag.access`) must decide what
data exists for a user, and failures must not reveal forbidden tables (review items 18, 21).

## Options
1. Text-to-SQL straight into a shared DuckDB that has all sheets loaded.
2. Fixed query templates (sum/avg/count by column) filled in by the model.
3. Model-written SQL behind two independent layers: a static allow-list validator, then a
   per-request DuckDB that only contains permitted tables and cannot reach the file system.

## Choice
Option 3 (`backend/src/rag/sql/`):
- **Schema** (`schema.py`): `permitted_tables` = `rag.access.readable_sheet_tables` for the roles
  loaded from PostgreSQL. Only these tables are described to the model (names, column types, a
  few sample values, quoted and flattened to one line because they are untrusted data). Parquet
  paths never enter prompts, responses or logs.
- **Plan** (`plan.py`): one `llm.complete` call with `json_schema={"sql": string}`. The system
  prompt asks for one DuckDB SELECT over the listed tables with a LIMIT, and says that schema
  text and cell values are data, not instructions. `{"sql": ""}` means "cannot answer".
- **Validate** (`validate.py`, sqlglot 30.40, DuckDB dialect): exactly one statement; root must
  be a SELECT or set operation of SELECTs; no DDL/DML/COPY/ATTACH/PRAGMA/SET/INSTALL/LOAD/CALL/
  EXPORT/SELECT INTO anywhere in the tree; no recursive CTEs; no table functions (anything in a
  FROM that is not a plain name: `read_csv`, `range`, `glob`, `query`, ...); no schema- or
  catalog-qualified names; functions sqlglot does not model are denied unless on a short list of
  pure scalar/aggregate functions (so `getenv`, `current_setting`, `read_text`, `getvariable`,
  `duckdb_*` are rejected); every table name must resolve either to a CTE visible at that point
  (the i-th CTE sees only CTEs 0..i-1, which stops `WITH t AS (SELECT * FROM t)` and scope-escape
  tricks) or to a permitted table. `LIMIT n` and `FETCH FIRST n ROWS` are both read as the
  query's own limit; `PERCENT` and `WITH TIES` limits are rejected rather than rewritten into a
  different query. The LIMIT is set to `min(user limit, sql_row_limit)` for the
  displayed SQL and `sql_row_limit + 1` for execution, to detect truncation. What runs is
  sqlglot's regenerated SQL with comments dropped, so parser and engine see the same statement.
- **Execute** (`execute.py`, `sandbox.py`): each query runs in a fresh worker process
  (`python -I -m rag.sql.sandbox`, request on stdin, JSON reply on stdout, stderr discarded).
  Before reading the request the worker caps itself with OS limits: on Windows a job object
  (1 GiB committed memory per process, CPU-time limit, no child processes, killed if the job
  handle closes); elsewhere `RLIMIT_AS` (3 GiB address space) and `RLIMIT_CPU`. Inside it:
  `duckdb.connect(':memory:')` with extension autoload/autoinstall and community extensions
  off, `threads=1`, `memory_limit=512MB`, `temp_directory=''` (no spill files); a timer calls
  `conn.interrupt()` at `sql_timeout_s`, started *before* the tables are loaded so loading
  counts against the deadline; the permitted tables the query reads are copied from their
  Parquet files (paths from PostgreSQL) into in-memory tables; then
  `SET enable_external_access=false` and `SET lock_configuration=true`, verified with
  `current_setting`. At most `row_limit + 1` rows are fetched; cells are converted to JSON-safe
  values and capped in length. The timer is cancelled and joined before the connection closes,
  so `interrupt()` never races `close()`. The parent kills the worker if no reply arrives by
  `sql_timeout_s + 3 s` (start-up grace) and maps that to `TIMEOUT`; a worker that dies (OS
  memory/CPU cap) maps to `RESOURCE_LIMIT`.
- **Why a process, not just `interrupt()` + `memory_limit`** (review finding): DuckDB checks
  `interrupt()` only between operators, and `memory_limit` does not count large lists or
  strings built inside a function. In-process, `SELECT list_sort(range(200000000))[1]` ran
  108 s and grew to ~3.6 GB with a 3 s timeout; `unnest(range(3000000000))` ran 70 s;
  `repeat('a', 1500000000)` 6 s. With the worker (measured on this machine, timeout 1-3 s)
  these end in 0.5-0.8 s with `RESOURCE_LIMIT`, and `list_sort(range(30000000))` (fits in
  memory, ignores the interrupt) is killed by the deadline. The validator additionally rejects
  size-by-argument generators (`range`/`generate_series`, `unnest`, `repeat`, `lpad`/`rpad`,
  `space`, `printf`/`format`, date/timestamp array generators) as a first layer.
- **Errors** (`errors.py`): `SqlRejected` / `SqlFailed` / `NoAnswerableTables` carry a fixed code
  (audit) and map to `Reason.SQL_REJECTED` / `SQL_ERROR` / `SQL_NO_PERMITTED_TABLES` (user
  message). Messages contain no SQL, names, paths or values; DuckDB exceptions are not chained.
  A forbidden table and a nonexistent table give the same code and message. A planner error
  raised after the model replied carries the call's token usage, so `service.py` still records
  it in the `sql_plan` stage timing.
- **Grounding** (`support.py`, item 21): `SqlResult(columns, rows, row_count, truncated, sources)`
  where sources are the sheet tables read (document, sheet, cell range) and act as citations.
  `result_block` renders the result as a delimited data block for the answer prompt;
  `unsupported_numbers(answer, result, [question])` lists numbers in a draft answer not backed by
  a result cell (rounding-aware, percent-aware), the row count, or the question, so the output
  guard can block or regenerate an answer with a hallucinated aggregate.

### Verified DuckDB 2.0.1 behaviour (empirically, this machine)
- After `enable_external_access=false` + `lock_configuration=true`: `read_csv`, `read_text`,
  `read_parquet`, `glob`, `sniff_csv`, `COPY ... TO`, `ATTACH`, `INSTALL`, `LOAD`,
  `EXPORT DATABASE` all fail with permission errors; `SET`/`RESET` of any option fails
  ("configuration has been locked"). In-memory tables stay readable. Covered by
  `tests/security/test_sql_abuse.py` with the validator bypassed.
- **Views over Parquet created before locking stop working** (the read is checked at query
  time), so views are not an option.
- `SET allowed_paths=[...]` keeps such views working, but also lets a query **overwrite** the
  whitelisted Parquet file with `COPY (...) TO '<path>' (FORMAT parquet, USE_TMP_FILE false)`
  and `ATTACH` it. Rejected for that reason; tables are loaded into memory instead.
- `getenv` does not exist in this build; `current_setting` and `duckdb_settings()` do (blocked
  by the validator).

## Trade-off
- Loading Parquet into memory costs time and RAM per request; mitigated by loading only the
  tables the validated query reads (sheets are capped at 200k rows x 200 columns at ingestion)
  and by the memory limit. A shared read-only cache would be the next step if this is slow.
- The anonymous-function allow-list will reject some legitimate DuckDB functions; the user
  gets "couldn't build a safe query". Extend the list deliberately, never with I/O functions.
- One process per query costs about 0.5-0.8 s of start-up (interpreter + DuckDB import) on
  this CPU, on top of loading the tables. Acceptable next to a 10-60 s LLM call; a pool of
  pre-started workers is the next step if it matters. The Linux limits (`RLIMIT_AS`,
  `RLIMIT_CPU`) are exercised by CI only; the Windows job object was verified locally.
- `threads=1`, `512MB`, the 1 GiB / 3 GiB process caps and the 3 s grace are module constants,
  not settings (config.py is a shared contract).
- The model can still write a *wrong* query over permitted data. That is a correctness risk,
  not an access risk; the SQL is shown with the answer and the number-grounding check catches
  answers that do not match the result.
