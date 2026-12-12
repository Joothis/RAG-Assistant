# Progress

## Milestone 0 — Machine check and plan (2026-12-12) ✅
- Machine checked and inference speed measured; plan in `docs/PLAN.md`, approved.

## Milestone 1 — Skeleton, compose, auth, roles, CI (2026-12-13) ✅

Built:
- `backend/` uv project (Python 3.12.13), dependencies pinned exactly, `uv.lock` committed.
- FastAPI app: `POST /auth/login` (OAuth2 password form → JWT), `GET /me`, `GET /admin/users`
  (admin only), `GET /health`, `GET /ready` (checks Postgres). Request id + JSON access log per
  request.
- Auth: Argon2 (pwdlib), PyJWT HS256 with explicit algorithm list and required claims. The token
  holds only the user id; roles are loaded from Postgres on every request (ADR 0002). Unknown email
  and wrong password return identical 401s, and a dummy hash is verified for unknown emails.
- PostgreSQL schema via Alembic `0001`: `users`, `user_roles` (enum `app_role`).
- Seed command `rag-seed` with 7 demo users including a multi-role user (`docs/RBAC.md`).
- `docker-compose.yml`: postgres 18, qdrant v1.20.3, api (migrates on start), healthchecks, ports
  bound to 127.0.0.1 only.
- `Makefile`, `scripts/init_env.py` (random secrets into `.env`), GitHub Actions workflow.
- Docs: `CLAUDE.md`, `docs/RBAC.md`, ADRs 0001–0006.

Verified (run on 2026-12-13):
- `make check` on Windows: ruff clean, mypy strict clean (30 files), **40 tests passed**
  (14 unit, 14 integration, 12 security) against the compose Postgres.
- Same lint/mypy/tests replayed in a `python:3.12-slim` Linux container against Postgres: 40 passed;
  `-m security`: 12 passed.
- `make up` from scratch: all three containers healthy; `make seed`; manual check: emma → roles
  `employee`, `/admin/users` 403; henry → `employee, hr`, 403; ada → `admin, employee`, 200.

Not verified / open:
- The GitHub Actions workflow itself has not run (no remote yet). Its commands were replayed locally
  in Linux, but action versions and service-container wiring are only checked once it is pushed.
- No rate limiting on login yet (planned for milestone 9).
- Qdrant runs but is not used yet; `/ready` checks Postgres only.

Next: milestone 2 — synthetic corpus and ingestion.
