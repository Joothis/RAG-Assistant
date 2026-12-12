# 0006 — Tracing in PostgreSQL; Langfuse optional and untested on this machine

Status: accepted (2026-12-12)

## Context
Per-stage timings and token counts are needed for the eval report. Langfuse is now v4; self-hosting
needs Postgres, ClickHouse, Redis, MinIO and a gateway, with a stated minimum of 4 cores / 16 GiB,
which is all of this laptop's memory.

## Options
1. Langfuse as the tracing backend.
2. Structured logs plus a `stage_timings` table in PostgreSQL; Langfuse as an opt-in profile.

## Choice
Option 2. The Langfuse profile and SDK hook are off by default and documented as untested here.

## Trade-off
No trace UI by default; the eval report and admin latency view cover what the project needs.
