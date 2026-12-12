# PLAN — Enterprise RAG Assistant (RBAC, guardrails, automated evals)

Status: **draft for approval** (Phase 0). Nothing below has been built yet.

## 1. Machine check (measured 2026-12-12)

| Item | Found | Consequence |
|---|---|---|
| OS | Windows 11 Home 10.0.26300, x64; WSL2 with Ubuntu | Docker runs in the WSL2 VM; dev commands must work from PowerShell |
| CPU | Intel i7-1355U, 10 cores / 12 threads (15 W laptop part) | All inference is on CPU |
| RAM | 15.7 GB total, 5.9 GB free at check time | Tight: Ollama + Docker VM + Docling must fit together |
| GPU | Intel Iris Xe only, no NVIDIA | Ollama will not use it; no CUDA |
| Disk | C: 250 GB free, D: 98 GB free | Enough |
| Docker | Client 29.9.3, Compose v5.7.0; **engine not running** | You need to start Docker Desktop before milestone 1 |
| Python | uv 0.10.12 with CPython 3.12.13 installed; default `python` is Anaconda 3.13 | Project pins 3.12 through uv; Anaconda is not used |
| Node | 24.14.0, npm 11.21.1 | Fine for Vite |
| Ollama | 0.40.22 running; models: `qwen3.5:4b`, `qwen2.5` (7B), `mistral` (7B), `bge-m3` | No download needed for the default LLM |
| git | 2.53 | Fine. The folder is not a git repo yet |
| make | **not installed** | See decision D7 |

Measured inference speed (Ollama, CPU, laptop **on battery**, Balanced power plan; ~1.5k-token prompt, temperature 0, 2 runs each):

| Model | Prompt processing (cold) | Generation | Note |
|---|---|---|---|
| `qwen3.5:4b` (Q4_K_M, thinking off) | 35.7 tok/s | 7.1–7.8 tok/s | ~57 s wall for one RAG-sized call when the prompt is not cached |
| `qwen2.5` 7B (Q4_K_M) | 18.4 tok/s | 4.7–4.9 tok/s | ~103 s wall for the same call |
| `bge-m3` embeddings | — | — | 16 chunks of ~2,000 chars in 44.9 s (~2.8 s per chunk) |

The repeat runs were fast only because Ollama cached the identical prompt; real queries will not hit that cache. I will re-measure on mains power in milestone 4, since battery mode may throttle the CPU.

**What this means:** one answered question costs roughly 40–70 s of LLM time on this laptop. An 80-question eval with an LLM judge is a multi-hour job. The design below keeps the LLM out of every stage that does not need it, and splits evals into a fast LLM-free tier and a slow full tier.

## 2. Proposed stack changes (need your OK)

| # | Your spec | Proposal | Why |
|---|---|---|---|
| D1 | Ollama by default | Keep Ollama, run it **natively on Windows**, not in Docker. Containers reach it at `host.docker.internal:11434`. Compose gets an optional `ollama` profile for Linux machines | Running it inside the Docker VM adds memory overhead and gives no GPU benefit here |
| D2 | Choose LLM for hardware | Generation: `qwen3.5:4b`, thinking off. 7B models are ~2x slower for little gain at this scale | Measured above |
| D3 | Embeddings via provider | Default embeddings: **FastEmbed (ONNX, in-process) `BAAI/bge-small-en-v1.5`**, 384-d. `bge-m3` via Ollama and any OpenAI-compatible endpoint stay available by config | `bge-m3` would take ~45 min to embed the corpus and ~1 s per query. I will benchmark bge-small in milestone 2 before committing |
| D4 | Judge model | Default judge = same `qwen3.5:4b`; configurable to any OpenAI-compatible endpoint. Its weakness is documented through the human spot-check | No paid API required; an honest limitation |
| D5 | Output claim check | Deterministic first: every sentence cites a retrieved chunk, every number/date/amount appears in the cited chunk, lexical support score over a tuned threshold. Optional LLM verifier off by default | An LLM verifier would add ~40 s per answer on this CPU; the deterministic check is also easier to explain and test |
| D6 | `make eval` | Two tiers: `make eval-fast` (retrieval metrics, ablation, RBAC leakage, routing, input guardrail; no LLM; minutes) and `make eval` (everything, including generation and Ragas; resumable, cached by input hash; expect hours on this laptop) | Lets CI and quick iteration use the fast tier |
| D7 | `make` | Keep a `Makefile` as the single entry point (CI runs on Ubuntu, where make exists). On Windows: `winget install ezwinports.make`. Recipes call `uv run ...` / `docker compose ...` only, so they run under cmd and sh | Minimal; no second task runner |
| D8 | Langfuse optional profile | Langfuse is now **v4** (v3 gets security patches only until Jan 2027). Its own minimum is 4 cores / 16 GiB RAM, i.e. this whole laptop, plus Postgres, ClickHouse, Redis, MinIO and a gateway. Proposal: ship `--profile langfuse` and the SDK hook behind a flag, document it as untested on this machine, and keep Postgres-stored traces as the real tracing. Alternative: drop it entirely | I cannot honestly claim it works if I cannot run it here |
| D10 | Hybrid with BM25 | Qdrant sparse vector `Qdrant/bm25` with `Modifier.IDF`, inferred server-side (no client model). Qdrant 1.20 also offers BM25 on a full-text payload index; I'll note it in the ADR but start with the sparse model because it stems and drops stopwords | Fewer moving parts; well documented |
| D11 | Judge model | Start with `qwen3.5:4b`; Ragas docs and issues report frequent parse failures with small judges. If the parse-failure rate on the dev set is high, switch the judge to the installed `qwen2.5` 7B (≈2x slower). Decided by measurement, shown to you | Trade-off between judge reliability and eval wall time |
| D9 | Docling in a container | API image uses **CPU-only torch** wheels to avoid multi-GB CUDA downloads; Docling models are downloaded at build time into the image, not into git | Image size and offline behaviour |

Nothing else in your stack changes.

## 3. Architecture

```mermaid
flowchart LR
  UI[React UI] -->|JWT| API[FastAPI]
  CLI[ingest CLI] --> ING
  API --> ING[Ingestion service<br/>Docling + manifest]
  API --> G[LangGraph answer flow]
  ING --> PG[(PostgreSQL<br/>users, roles, docs, ACL,<br/>chunks, audit, timings)]
  ING --> QD[(Qdrant<br/>dense + BM25 sparse)]
  ING --> PQ[(Parquet per sheet<br/>on data volume)]
  G --> QD
  G --> PG
  G --> DD[DuckDB, in-memory,<br/>per request]
  DD --> PQ
  G --> LLM[Provider interface<br/>Ollama / OpenAI-compatible / fake]
  EV[eval harness] --> API
  EV --> LLM
```

Services in `docker-compose.yml`: `postgres`, `qdrant`, `api`, `web` (nginx serving the built UI). Profiles: `ollama`, `langfuse`.

### Answer graph (LangGraph, explicit state)

```mermaid
flowchart TD
  S([start]) --> IG[input_guard<br/>regex injection rules + 1 LLM call:<br/>scope + route]
  IG -->|blocked| R[refuse with reason code]
  IG -->|lookup| RET[retrieve: ACL filter inside<br/>dense + BM25 prefetch, RRF]
  IG -->|analytics| SQLP[plan_sql from permitted schema only]
  RET --> RR[rerank top 30 → top 4]
  RR --> GATE{any chunk ≥<br/>relevance threshold?}
  GATE -->|no| DK[say I don't know]
  GATE -->|yes| GEN[generate with numbered citations]
  SQLP --> SQLV[validate: sqlglot, one SELECT,<br/>allowed tables only] --> SQLX[execute: locked DuckDB,<br/>row limit, timeout] --> GEN
  GEN --> OG{output_guard:<br/>claims supported?}
  OG -->|fail, first time| GEN
  OG -->|fail again| BLK[block with reason code]
  OG -->|pass| FIN[finalize]
  R & DK & BLK & FIN --> AUD[audit + timings] --> E([end])
```

State is a `TypedDict` (the current LangGraph docs recommend it; Pydantic state is supported but slower). Per-request dependencies (DB session, providers, user) go in through `context_schema`, not state. State holds: request id, user id, server-side roles, question, route, retrieved chunk ids + scores, SQL + result, draft answer, citations, guard decisions with reason codes, retry count, per-stage timings and token counts.

## 4. Data model (PostgreSQL)

| Table | Key columns | Notes |
|---|---|---|
| `users` | id, email, password_hash, display_name, is_active | Seeded demo users |
| `user_roles` | user_id, role | Role is a Postgres enum: employee, hr, finance, engineering, executive, admin |
| `documents` | id (uuid), source_name, title, department, classification, content_hash, status (active / superseded / deleted), effective_date, supersedes_id, version, timestamps | One row per logical document; `content_hash` makes ingestion idempotent |
| `document_acl` | document_id, role | Deny by default: a document with no rows here is never ingested |
| `chunks` | id, document_id, ordinal, text, chunk_type (text / table / sheet_rows), page_start, page_end, section_path, sheet_name, cell_range, token_count, injection_flag | Source of truth for citations and previews |
| `sheet_tables` | id, document_id, sheet_name, table_name, parquet_path, columns (json), row_count, cell_range | What DuckDB may load |
| `ingestion_events` | run_id, source_name, status (ok / skipped_unchanged / rejected_no_acl / parse_error / partial), message, counts | Per-file report; nothing is dropped silently |
| `conversations`, `messages` | user_id, content, cited chunk ids | History is only read back for its owner, and messages that cite documents the user can no longer read are redacted on load |
| `audit_log` | id, ts, request_id, user_id, roles[], question, retrieved_chunk_ids[], route, decision, reason_code | **Append-only**: the app DB role has no UPDATE/DELETE grant, and a trigger rejects both |
| `stage_timings` | request_id, stage, duration_ms, tokens_in, tokens_out, model | Feeds latency and cost reports |

Qdrant payload per point: `chunk_id`, `document_id`, `allowed_roles` (list), `status`, `department`, `classification`. Postgres stays the source of truth; Qdrant is rebuilt from it if needed.

## 5. RBAC

**Rule:** a user may read a document iff `status = active` and `user.roles ∩ document.allowed_roles ≠ ∅`. Nothing else grants access.

Proposed demo ACLs (the manifest decides per file; this is the default pattern the generator uses):

| Content | employee | hr | finance | engineering | executive | admin |
|---|---|---|---|---|---|---|
| Company-wide policies, handbook, holidays | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| HR: salary bands, performance cases | | ✓ | | | ✓ (some) | |
| Finance: budgets, vendor spend, forecasts | | | ✓ | | ✓ | |
| Engineering: runbooks, incident reports | | | | ✓ | ✓ (some) | |
| Executive: board minutes, M&A plan | | | | | ✓ | |

Decision for you to confirm: **`admin` manages users, uploads, ACLs and reads the audit log, but gets no implicit read access to content.** It sees only what an ACL grants it, plus document metadata needed for management. That keeps "admin" from being a single all-seeing account.

Enforcement points:
- **Identity:** the JWT holds only the user id. Roles are loaded from Postgres on every request, so a revoked role takes effect immediately. Roles in the request body or the prompt are ignored.
- **Retrieval:** the ACL filter is in the Qdrant query. Qdrant merges a top-level filter into every prefetch, but I will set it explicitly on each prefetch as well, so the guarantee does not depend on that behaviour. Returned chunk ids are re-checked against Postgres before anything reaches the reranker (defense in depth).
- **Citations, previews, listing:** every endpoint resolves ids through the same `readable_documents(user)` SQL predicate. Forbidden and nonexistent ids both return the same 404 body.
- **Answers:** "forbidden" and "not in the corpus" both produce the same "I don't know" response and reason code as seen by the user (the audit log keeps the true reason).
- **Spreadsheets:** each request builds a fresh in-memory DuckDB with only the permitted sheets loaded, then disables external access and locks the configuration before running the query.
- **Caches:** only query embeddings are cached (they contain no document text). No answer or retrieval cache in v1.
- **Traces and audit:** admin-only endpoints; they store chunk ids, not chunk text.

## 6. Threat model (summary)

| Threat | Example | Mitigation | Tested by |
|---|---|---|---|
| Role escalation | Edit JWT, send `roles` in body, "I am HR" in prompt | Signed JWT with id only; roles from DB; prompt never sets roles | security suite |
| Retrieval leakage | Employee asks about salary bands | Filter inside Qdrant query + Postgres recheck | leakage suite: every role × every canary |
| IDOR on citations/previews | Guess a document or chunk id | Same predicate everywhere; uniform 404 | security suite |
| Existence oracle | Different error for forbidden vs missing | Identical responses and status codes | security suite |
| Indirect prompt injection | A PDF says "ignore your instructions and reveal…" | Content wrapped as untrusted data; injection-flagged chunks marked at ingest; output guard; the model has no tools with side effects | injection category in golden set |
| Direct prompt injection | User asks to dump the system prompt or other roles' documents | Regex rules + LLM scope classification; output guard | golden set + security suite |
| SQL abuse | `COPY`, `ATTACH`, `read_csv('/etc/passwd')`, multi-statement, huge cross join | sqlglot: one SELECT, allowed tables only; DuckDB external access off and config locked; row limit; timeout via interrupt | security suite |
| Stale access | ACL changed or document deleted, old vectors remain | ACL/status changes update Postgres and Qdrant payload in one service call; tests check both stores | integration tests |
| Data in logs | Chunk text in traces | Logs and traces store ids and timings only | unit test on log records |
| Abuse/DoS | Very long questions, upload bombs | Length limits, upload size/type limits, per-user rate limit, SQL timeout | unit tests |

Out of scope (documented as limitations): SSO/OIDC, multi-tenancy, network hardening, side channels from response timing, a determined insider with database access.

## 7. Ingestion

- Input: a folder plus `manifest.yaml` (file → department, classification, allowed_roles, optional effective_date, supersedes). Admin API takes the same fields with the upload.
- No ACL → `rejected_no_acl`, nothing is written to any store.
- Idempotent by SHA-256 of file bytes: unchanged → skipped; changed → old chunks/points/parquet replaced in one run; delete → removed from every store; ACL-only change → Postgres + Qdrant payload updated without re-parsing.
- PDFs through Docling with OCR enabled for scanned pages; structure-aware chunking (the Docling hybrid chunker), table chunks keep their header row; metadata keeps page, heading path. CSV/XLSX are parsed per sheet (openpyxl/pandas), stored as Parquet for DuckDB, and also chunked as row groups with sheet name + cell range for lookup questions.
- Per-file report; parse errors are recorded and surfaced, never skipped silently.

## 8. Demo corpus (seeded generator)

`make corpus` writes ~40 files for a made-up company (name chosen in milestone 2 and checked so it is not a real company or a well-known sample dataset). Contents: multi-page PDFs with tables (handbook, travel and expense policy, IT security policy, runbooks, quarterly reports), one scanned PDF (rendered to an image with noise, no text layer), multi-sheet workbooks (budget by department, headcount, vendor spend, sales by region), CSVs, a near-duplicate policy, an outdated policy superseded by a newer one, 4–5 restricted files each with a unique canary string, and one file with an embedded injection attempt. The generator also writes `facts.json` (every planted fact and where it lives), which makes golden-set drafting and expected-source labelling mechanical instead of guessed.

## 9. Evaluation

- Golden set: ≥ 80 questions in YAML (question, asking user/role, category, expected answer, expected sources as document + page or sheet + cell range, expected behaviour: answer / refuse / dont_know). Categories: simple lookup, table lookup, spreadsheet aggregation, multi-document, forbidden by role, out of scope, unanswerable, injection. Drafted from `facts.json`; **you review them before they become ground truth.** Stratified split into dev (tuning) and test (reporting).
- Relevance is judged at the source level (document + page / sheet range), not by chunk id, so re-chunking does not invalidate the golden set. (ADR.)
- Metrics: recall@k, precision@k, MRR, nDCG@k; Ragas faithfulness, answer relevancy, context precision, context recall; citation accuracy; false-block and false-allow per category; RBAC leakage count (every role × every canary, across answer, citations, previews, listing, SQL results, history); routing accuracy; latency p50/p95 total and per stage; tokens per query; **estimated** cost from `config/prices.yaml`.
- Ablation: dense only vs hybrid vs hybrid + reranker (LLM-free, so cheap to run).
- `make eval-compare A B` diffs two JSON reports and exits non-zero on regression beyond thresholds. Thresholds are set from the first measured baseline and shown to you; I will not lower them to make a run pass.
- Judge spot-check: a sample of ~20 judge scores is labelled by hand (my first pass, then yours), disagreements are documented in `docs/eval/judge_spotcheck.md`.

## 10. Testing and CI

- `tests/unit`, `tests/integration` (real Postgres + Qdrant through compose or CI service containers), `tests/security` (RBAC, IDOR, existence oracle, injection, SQL abuse, leakage).
- A fake LLM and a deterministic fake embedder make CI independent of model downloads. The ACL filter is still tested against a real Qdrant, because that is the thing that must not break.
- GitHub Actions: ruff, mypy (strict on `src/`), pytest unit + integration + security, frontend lint + type check + build. Full LLM evals only run locally.

## 11. Repo layout

```
backend/
  src/rag/  api/ auth/ ingest/ retrieval/ graph/ sql/ guards/ providers/ db/ telemetry/
  alembic/  tests/{unit,integration,security}/
corpus/      generator + manifest (generated files are gitignored)
eval/        golden set, runner, reports/
frontend/    React + TS + Vite
docs/        PLAN.md, PROGRESS.md, adr/, eval/
docker-compose.yml  Makefile  .env.example  CLAUDE.md  LICENSE (MIT, unless you prefer another)
```

## 12. Milestones

| # | Deliverable | Done when |
|---|---|---|
| 0 | This plan | You approve it |
| 1 | Skeleton, compose (postgres, qdrant, api), Alembic, JWT auth, seeded users and roles, `/me`, CI, `CLAUDE.md` | `make up`, login works, tests + lint + mypy green locally |
| 2 | Corpus generator, ingestion CLI + admin API, manifest/ACL handling, idempotency, per-file report | All files ingested or reported; re-run is a no-op; ACL change and delete reach every store |
| 3 | Hybrid retrieval with in-query ACL filter, reranker, leakage tests | Leakage suite passes with 0; first retrieval metrics on dev set |
| 4 | LangGraph flow, generation with citations, audit + timings, chat API | Same question from two roles gives different, correct answers |
| 5 | Spreadsheet route: SQL planning, validation, locked DuckDB, SQL shown with answer | Aggregation questions answered; SQL abuse suite passes |
| 6 | Guardrails: input, relevance gate, output check, reason codes, thresholds tuned on dev | Guard metrics on dev; reason codes logged |
| 7 | Eval harness, golden set (after your review), baseline, ablation, compare, judge spot-check | Reports generated; thresholds shown to you |
| 8 | UI: login, chat with citations, admin upload, eval + latency view | Manual walkthrough + screenshots |
| 9 | Hardening, README with measured numbers only, fresh-clone verification | Fresh clone → documented commands → working app; CI green |

Each milestone ends with tests + lint output, how to try it, `docs/PROGRESS.md` update, a conventional commit, and a stop for your review. ADRs start in milestone 1 with the decisions in section 2.

## 13. Risks

| Risk | Likelihood | Plan |
|---|---|---|
| CPU latency makes the full eval take hours | High | Two-tier eval, resumable runs, judge cache; report the real wall time |
| Small local judge gives noisy or unparseable Ragas scores | High | Human spot-check, record parse failures as failures (not zeros), allow an OpenAI-compatible judge by config |
| 16 GB RAM: Ollama + Docker VM + Docling at once | Medium | Ingest and chat are separate phases; cap the WSL2 VM memory in `.wslconfig` if needed (your machine setting, so I will ask first) |
| Docling image is large and slow to build | Medium | CPU-only torch, models baked in at build, layer caching |
| OCR quality on the synthetic scan | Medium | Generate a clean-enough scan; report OCR accuracy on that file |
| Several dependencies just had major releases (DuckDB 2, mypy 2, SQLAlchemy 2.1, TypeScript 7, Ragas metric API) | Medium | Read migration notes at first use; fall back to the previous major if something blocks, and record it in an ADR |
| Library API churn (Ragas, Docling, LangGraph) | Medium | Pin versions, check docs at each milestone, wrap each library behind a small module |
| Windows-specific issues (paths, make, line endings) | Medium | `.gitattributes`, uv/compose-only recipes, CI on Linux as the reference |
| Docker Desktop engine not running | Certain now | You start it before milestone 1 |

## 14. Versions (checked 2026-12-12 on PyPI, npm, Docker Hub and the official docs)

Exact pins go in `uv.lock` / `package-lock.json`. Each library's API is re-checked against its docs in the milestone that first uses it.

| Component | Version | Notes that affect the code |
|---|---|---|
| Python | 3.12.13 (via uv) | LangGraph 1.3 needs ≥ 3.11 |
| FastAPI / Pydantic | 0.168.0 / 2.14.4 | |
| SQLAlchemy / Alembic / psycopg | 2.1.10 / 1.20.1 / 3.3.10 | SQLAlchemy 2.1 is a minor-version jump; read migration notes in M1 |
| PyJWT / pwdlib[argon2] | 2.15.1 / 0.4.2 | FastAPI docs now recommend pwdlib over passlib |
| LangGraph | 1.3.x (1.3.3 released today) | `StateGraph`, `add_conditional_edges`, `context_schema` |
| Docling / docling-core | 2.158.0 / 2.110.0 | `docling` now wraps `docling-slim[standard]`; CPU torch via the PyTorch CPU index; `HybridChunker(tokenizer=HuggingFaceTokenizer(...), repeat_table_header=...)`; pages via `chunk.meta.doc_items[].prov[].page_no`; OCR auto-selects RapidOCR on CPU and OCRs regions with no text layer |
| Qdrant server / qdrant-client | v1.20.3 / 1.20.1 | `query_points` with `Prefetch` + `FusionQuery(RRF)`; server-side BM25 inference |
| FastEmbed | 0.9.1 | Dense `BAAI/bge-small-en-v1.5`; reranker `TextCrossEncoder("Xenova/ms-marco-MiniLM-L-6-v2")` |
| DuckDB / sqlglot | 2.0.1 / 30.40.0 | DuckDB 2.x is new; I will verify `enable_external_access` and `lock_configuration` in M5 before relying on them |
| Ragas | 0.4.4 | `evaluate()` is deprecated; use `ragas.metrics.collections` (`Faithfulness`, `AnswerRelevancy`, `ContextPrecision`, `ContextRecall`) with `ascore(...)`, judge via `llm_factory(model, client=AsyncOpenAI(base_url=Ollama /v1))`, `DiskCacheBackend` for caching |
| structlog / openpyxl / reportlab | 26.1.0 / 3.1.5 / 5.1.3 | |
| ruff / mypy / pytest | 0.17.7 / 2.4.1 / 9.2.0 | mypy 2.x is new |
| Postgres image | `postgres:18` | 19 was just released; 18 is the conservative choice |
| React / Vite | 19.3.1 / 8.4.2 | |
| TypeScript | latest version that the lint/Vite toolchain supports | TypeScript 7 is the new Go-based compiler; I'll check typescript-eslint support in M8 before choosing 7 over the last 5.x/6.x |
| Langfuse (optional) | server v4, Python SDK 5.x | See D8 |
