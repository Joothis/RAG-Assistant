# 0005 — Two-tier evaluation

Status: accepted (2026-12-12); details settled in milestone 7

## Context
On this CPU one answered question costs roughly 40–70 s of LLM time, and an LLM judge multiplies
that. An 80-question run with Ragas takes hours. CI has no LLM.

## Options
1. One full eval only.
2. A fast tier without any LLM plus a full tier.

## Choice
Option 2. `make eval-fast`: retrieval metrics, ablation, RBAC leakage, routing and input-guard
checks, no LLM. `make eval`: everything including generation and Ragas, resumable and cached by
input hash. CI runs the fast tier's security part with a fake LLM.

## Trade-off
Answer-quality regressions are only caught by a local full run. The full run's wall time is
reported as measured.
