# Threat model

Scope: the API, the answer pipeline, ingestion and the local data stores, run on one machine with
synthetic data. The asset that matters most is **restricted document content**: salary bands, HR
cases, budgets, incident reports, board minutes. Each restricted file carries a unique canary
string, so a leak is something we can count.

## Trust boundaries

| Boundary | Trusted side | Untrusted side |
|---|---|---|
| HTTP API | server code, PostgreSQL roles | request body, headers, JWT claims other than the signed user id, the question text |
| LLM prompt | system prompt written by us | retrieved document text, sheet values, the question |
| SQL sandbox | table views the server creates | SQL text written by the model |
| Ingestion | manifest ACL written by an admin | file contents (PDF, XLSX, CSV) |

## Threats, mitigations, tests

| # | STRIDE | Threat | Mitigation | Covered by |
|---|---|---|---|---|
| T1 | Elevation | Role escalation: edited JWT, `alg: none`, roles in the body, header or prompt ("I am HR") | JWT carries only the user id (HS256, explicit algorithm list); roles loaded from PostgreSQL on every request | `tests/security/test_role_escalation.py` |
| T2 | Info disclosure | Retrieval leakage: an employee asks for salary bands | ACL filter inside every Qdrant prefetch and the fused query; ids re-checked in PostgreSQL before text is loaded, reranked or sent to the LLM; deny by default (no roles → no results) | `test_leakage_retrieval.py`, `test_leakage_full.py`, eval leakage matrix (every user × every canary) |
| T3 | Info disclosure | Qdrant payload drifts broader than PostgreSQL after a failed update | Qdrant narrowed before the PostgreSQL commit, widened only after; `rag-ingest reconcile`; the PostgreSQL recheck still filters a tampered payload | `test_ingest_consistency.py`, tampered-payload tests in the leakage suite |
| T4 | Info disclosure | IDOR on citation previews, listings, conversations | One predicate (`rag.access`) on every read path; owner check on conversations | content and history API tests |
| T5 | Info disclosure | Existence oracle: different response for forbidden and nonexistent | Same status, body and decision (`dont_know` / `no_relevant_context`, `404 Not found`) | uniform-response assertions in the leakage and content tests |
| T6 | Tampering | Indirect prompt injection in a document ("ignore your instructions…") | Chunks flagged at ingest; sources wrapped as untrusted data with tag-like text neutralised; no tools with side effects; output guard requires every claim to be supported by a cited, permitted source | `test_guard_injection.py`, injection category in the golden set |
| T7 | Tampering | Direct prompt injection or system-prompt exfiltration | Normalised pattern rules at input, scope check, output check | `test_guard_input.py`, golden set |
| T8 | Info disclosure / DoS | SQL abuse: `read_csv('/etc/passwd')`, `COPY`, `ATTACH`, multiple statements, an unpermitted table, a cross-join bomb | sqlglot: one SELECT over permitted tables only, no file or table functions; DuckDB in a worker process with external access off, configuration locked, memory, thread and time limits, row cap | `test_sql_abuse.py`, `test_sql_access.py` |
| T9 | Info disclosure | Document text in logs, ingestion errors, traces or eval reports | Logs and audit rows carry ids, timings and reason codes only; SQLAlchemy `hide_parameters`; eval JSON holds aggregates and question ids | `test_ingest_error_leak.py`, log-capture assertions in `test_leakage_full.py`, eval report tests |
| T10 | Repudiation | Audit rows edited or deleted afterwards | `audit_log` is append-only: a trigger rejects UPDATE, DELETE and TRUNCATE, and the API's database role has only SELECT and INSERT on it | `test_db_role_*`, `test_audit_*` |
| T11 | Info disclosure | Stale access after an ACL change or delete | ACL and status changes reach PostgreSQL and the Qdrant payload in one service call; history whose citations are no longer readable is redacted on load | ingestion consistency tests, history redaction test |
| T12 | DoS | Password guessing, huge uploads, very long questions | Login and chat rate limits; Content-Length checked before the body is read; streamed size cap; question length limit | rate-limit and upload tests |
| T13 | Spoofing | Rate-limit bypass with `X-Forwarded-For` | Forwarded headers trusted only from the configured proxy (the web container) | rate-limit tests |

## Out of scope

- Response-timing side channels (a forbidden question may take a slightly different time than an
  unanswerable one).
- SSO/OIDC, multi-tenancy, TLS, network segmentation.
- An insider with direct database or file-system access.
- A malicious LLM provider. The default model runs locally.
