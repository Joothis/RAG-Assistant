# 0011 — Retrieval: ACL inside the Qdrant query, Postgres recheck, RRF hybrid, optional rerank

Status: accepted (2026-12-13)

## Context
Retrieval is where most RAG leaks happen. The rule (docs/RBAC.md) must hold before any text reaches
the reranker or the LLM. Qdrant's payload is a copy of the ACL and can drift from PostgreSQL (a
failed sync, a bug, tampering; review items 1 and 17). The corpus also holds an exact copy of a
policy under two names (`it_security_policy_2026.pdf`, `..._FINAL_final.pdf`), which would fill a
top-4 context with duplicates (review item 28). Everything runs on a laptop CPU.

## Options
1. Filter after search in Python (post-filter). Simple, but forbidden ids are scored and loaded,
   and top-k shrinks unpredictably. Rejected.
2. Filter inside Qdrant only. Correct while Qdrant agrees with Postgres; no defense if it does not.
3. Filter inside Qdrant and recheck the candidate ids in PostgreSQL before loading any text.
4. For fusion: Qdrant RRF vs DBSF vs weighted client-side fusion.
5. For reranking: none, a FastEmbed cross-encoder, or the LLM as reranker.

## Choice
Option 3, in `rag.retrieval.Retriever.retrieve(session, roles, question, mode=...)`:

1. **Search.** `qdrant_access_filter(roles)` is set on each `Prefetch` and on the top-level
   query (not only inherited), so Qdrant only scores readable, active points.
   - `dense`: `query_points(using="dense")`.
   - `hybrid`: two prefetches (`dense`, and `bm25` with `models.Document(text, "Qdrant/bm25")`),
     fused with `FusionQuery(RRF)`. RRF needs no score calibration between cosine and BM25.
   - `hybrid_rerank`: `hybrid`, then a cross-encoder.
   Each branch fetches `RETRIEVAL_PREFETCH_K` (30) candidates.
2. **Recheck.** `readable_chunk_ids(session, roles, candidate_ids)`, the same SQL predicate used
   by every other read path. Candidates Qdrant returned but Postgres denies are dropped and
   logged as `retrieval_acl_drift` (ids only).
3. **Load.** Text and citation metadata come from PostgreSQL for the permitted ids, with the
   same predicate in the `WHERE` clause again, so an ACL change between 2 and 3 cannot widen
   access.
4. **De-duplicate.** Chunks whose normalised text has the same first and last 200 characters are
   collapsed; the better-ranked one stays. Superseded documents never get here (status filter).
5. **Rerank** (optional). FastEmbed `TextCrossEncoder` (`RERANKER_MODEL`, default
   `Xenova/ms-marco-MiniLM-L-6-v2`), loaded lazily once per process from `MODEL_CACHE_DIR`,
   scores the de-duplicated candidates; the best `RETRIEVAL_TOP_K` (4) are returned with
   `rerank_score`. The relevance gate (milestone 6) compares `RetrievedChunk.relevance`.

Empty roles or a blank question return an empty result without touching Qdrant. Query embeddings
are cached in-process (LRU, 512); they contain no document text. There is no result cache.
`RetrievalResult` carries `candidate_ids`, `dropped_by_recheck`, `dropped_as_duplicate` and
per-stage `durations_ms` (`embed`, `search`, `acl_recheck`, `rerank`).

The reranker is injected (a `Reranker` protocol), so tests use a fake scorer and CI never
downloads a model. `GET /documents` and `GET /chunks/{id}` use the same predicates; a forbidden,
superseded, nonexistent or malformed chunk id returns the same `404 {"detail":"Not found"}`.

## Trade-off
The recheck costs one indexed SQL query per request (a few ms here) and the predicate is applied
twice. That is cheap insurance: the tests tamper with Qdrant payloads (`allowed_roles`, `status`)
and show the recheck drops those chunks before the reranker sees them. If Qdrant drifts, recall
for the affected user can fall below top-k (fewer chunks) rather than leak; drift is visible in
logs. RRF ignores score magnitudes, so a very strong BM25 hit and a weak one are ranked only by
position; the cross-encoder corrects most of that. The cross-encoder costs about 0.5 s to load (from the local cache)
and about 0.8 s per query for 30 candidates of ~300 words on this CPU (measured manually, once). De-duplication is lexical, so
paraphrased duplicates are not collapsed; a per-document cap can be added if evals show crowding.
