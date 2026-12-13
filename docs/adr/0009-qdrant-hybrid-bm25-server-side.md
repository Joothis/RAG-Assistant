# 0009 — Hybrid index: dense + BM25 sparse vectors, BM25 computed by Qdrant

Status: accepted (2026-12-13); retrieval query details in milestone 3

## Context
Exact terms (invoice ids, policy names, canary-like codes) are poorly served by small dense
models. Qdrant 1.20 offers two BM25 routes: a sparse vector inferred from `Qdrant/bm25` with
`Modifier.IDF`, or BM25 scoring on a full-text payload index (new in 1.20).

## Options
1. Sparse `Qdrant/bm25` vectors, inferred server-side (verified working against v1.20.3).
2. Full-text payload index with BM25 scoring.
3. Client-side BM25 via FastEmbed.

## Choice
Option 1. One point per chunk with named vectors `dense` and `bm25`. The payload holds only what
filters need (`chunk_id`, `document_id`, `allowed_roles`, `status`, `department`,
`classification`, `injection_flag`) with keyword indexes; chunk text stays in PostgreSQL.

## Trade-off
Option 2 would avoid sparse vectors, but it requires storing chunk text in the payload and does
not stem or drop stopwords by default. Server-side inference ties us to Qdrant's BM25 tokenizer
(English stemming), which suits this corpus.
