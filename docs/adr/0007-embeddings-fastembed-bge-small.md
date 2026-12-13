# 0007 — Embeddings: FastEmbed `BAAI/bge-small-en-v1.5` by default

Status: accepted (2026-12-13)

## Context
Embeddings run on a laptop CPU at ingest (hundreds of chunks) and per query. Measured on this
machine (battery): `bge-m3` through Ollama embedded ~0.36 chunks/s. FastEmbed `bge-small-en-v1.5`
(ONNX, 384-d) embedded 64 chunks of ~250 tokens in 3.0 s (21 chunks/s) and one query in 6 ms.
The corpus is English.

## Options
1. `bge-m3` via Ollama (multilingual, 1024-d, ~60x slower here).
2. FastEmbed `bge-small-en-v1.5` in-process.
3. A hosted embedding API.

## Choice
Option 2 as the default, behind the `Embedder` interface (`fastembed`, `openai_compatible`, `fake`).
Ollama and hosted APIs are reachable through `openai_compatible` by configuration. The Docling
chunker uses the same model's tokenizer so chunk sizes match the embedding model's limits.

## Trade-off
Smaller model, English only, likely lower recall than `bge-m3` on hard queries. Hybrid BM25 and the
reranker compensate; the ablation in milestone 7 measures it. Changing the model requires
re-indexing; `ensure_collection` refuses a dimension mismatch instead of mixing vectors.
