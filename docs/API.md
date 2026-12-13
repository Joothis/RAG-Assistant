# HTTP API contract

Base URL: `http://localhost:8000`. All endpoints except `/health*` and `/auth/login` need
`Authorization: Bearer <jwt>`. Roles are always loaded from PostgreSQL on each request; the JWT
holds only the user id. Interactive docs: `/docs` (OpenAPI).

Errors use FastAPI's shape `{"detail": "..."}`. A document, chunk or conversation that is
forbidden **or** nonexistent returns the same `404 {"detail": "Not found"}`.

## Auth

| Method | Path | Body | Response |
|---|---|---|---|
| POST | `/auth/login` | form `username`, `password` | `{access_token, token_type}`; 429 when rate limited |
| GET | `/auth/me` | | `{id, email, display_name, roles[]}` |

## Chat

`POST /chat` and `POST /chat/stream` take the same body:

```json
{"question": "What is the hotel cap in Tier 1 cities?", "conversation_id": "uuid or null"}
```

`POST /chat` returns a `ChatResponse`:

```json
{
  "request_id": "uuid",
  "conversation_id": "uuid",
  "answer": "The cap is EUR 180 per night [1].",
  "decision": "answered | dont_know | refused | blocked",
  "reason_code": null,
  "route": "lookup | analytics | null",
  "citations": [
    {"n": 1, "chunk_id": "uuid", "document_id": "uuid", "title": "Travel Policy v3",
     "source_path": "general/travel_policy_v3.pdf", "page_start": 2, "page_end": 2,
     "section_path": "2. Limits", "sheet_name": null, "cell_range": null,
     "snippet": "first ~300 chars of the chunk"}
  ],
  "sql": null,
  "timings_ms": {"input_guard": 3.1, "retrieve": 41.0, "rerank": 610.2, "generate": 21000.0},
  "total_ms": 21700.4,
  "tokens": {"in": 1450, "out": 62}
}
```

For the analytics route, `sql` is:

```json
{"query": "SELECT region, SUM(amount_eur) ...", "columns": ["region", "total"],
 "rows": [["North", 120000]], "row_count": 4, "truncated": false,
 "sources": [{"table": "sales__q3", "sheet_name": "Q3", "source_path": "finance/sales.csv",
              "cell_range": "A1:F121", "document_id": "uuid", "title": "Sales"}]}
```

`decision` / `reason_code` values (reason codes are stable strings, logged and audited):

| decision | reason_code | Meaning |
|---|---|---|
| answered | null | Answer passed the output check |
| dont_know | `no_relevant_context` | Nothing the user may read cleared the relevance threshold (also what a forbidden document looks like) |
| dont_know | `sql_no_permitted_tables` | Analytics question but no readable sheet fits |
| refused | `out_of_scope` | Not a question about company documents |
| refused | `prompt_injection` | Input tried to override instructions or exfiltrate data |
| refused | `input_too_long` | Over `MAX_QUESTION_CHARS` |
| blocked | `unsupported_claims` | Output check failed twice |
| blocked | `sql_rejected` | Generated SQL failed validation |
| blocked | `sql_error` | Query failed or timed out |
| blocked | `llm_unavailable` | Model provider error |

`POST /chat/stream` returns `text/event-stream` with events:

| event | data |
|---|---|
| `stage` | `{"stage": "retrieve", "status": "start" or "end", "ms": 41.0}` |
| `token` | `{"text": "..."}`: draft tokens while generating; not yet verified |
| `reset` | `{}`: the draft was rejected and is being regenerated |
| `final` | a full `ChatResponse` (the verified answer replaces the draft) |
| `error` | `{"detail": "..."}` |

## Reading content (same access rule everywhere)

| Method | Path | Response |
|---|---|---|
| GET | `/documents` | Documents the caller may read: `[{id, title, source_path, department, classification, file_type, page_count, effective_date, status}]` |
| GET | `/chunks/{chunk_id}` | Citation preview `{chunk_id, document_id, title, source_path, text, page_start, page_end, section_path, sheet_name, cell_range}` or 404 |
| GET | `/conversations` | Caller's own conversations `[{id, title, created_at}]` |
| GET | `/conversations/{id}/messages` | Caller's own messages; an assistant message whose citations are no longer all readable is returned with `content` replaced by `"[redacted: cites documents you can no longer access]"` and `redacted: true` |

## Admin (role `admin`; no implicit content access)

| Method | Path | Notes |
|---|---|---|
| GET | `/admin/users` | users and roles |
| GET | `/admin/documents` | metadata + chunk counts, never text |
| POST | `/admin/documents` | multipart upload with ACL fields |
| PUT | `/admin/documents/{id}/acl` | `{"allowed_roles": [...]}` |
| DELETE | `/admin/documents/{id}` | removes from every store |
| GET | `/admin/ingestion/events` | per-file ingestion report |
| GET | `/admin/audit?limit=100` | audit rows (ids, decisions, reason codes; no chunk text) |
| GET | `/admin/metrics?hours=24` | request counts by decision/reason, latency p50/p95 total and per stage, tokens |
| GET | `/admin/eval/latest` | latest eval report JSON (from `eval/reports/latest.json`), 404 if none |

## Health

`GET /health` (liveness) and `GET /health/ready` (Postgres + Qdrant reachable).
