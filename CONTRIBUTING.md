# Contributing

1. `make init && make up && make seed` (see the README quickstart).
2. Install the hooks once: `uvx pre-commit install`.
3. Before pushing: `make check` (ruff, mypy strict, all tests) and, for UI changes,
   `cd frontend && npm run lint && npm run typecheck && npm test`.
4. Use conventional commits (`feat:`, `fix:`, `test:`, `docs:`, `chore:`, `refactor:`, `ci:`).
5. Schema changes go through a new Alembic migration in `backend/alembic/versions/`.
6. Anything that touches retrieval, previews, SQL or history must keep the RBAC leakage suite at
   zero (`make test-security`). Do not weaken a test or an eval threshold to make it pass.
7. Record significant design decisions as a short ADR in `docs/adr/`.
