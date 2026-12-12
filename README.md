# Enterprise RAG Assistant

An internal knowledge assistant for a fictional company: answers with citations, only from documents
the signed-in user's role may see, refuses what it should not answer, and measures itself.
Runs fully locally (Ollama, no paid API).

**Status: milestone 1 of 9** (skeleton, auth, roles, CI). See [docs/PROGRESS.md](docs/PROGRESS.md)
and [docs/PLAN.md](docs/PLAN.md). This README will get the architecture diagram, eval results and
design notes as those parts are built; it will only contain measured numbers.

## Quickstart (current state)

Requirements: Docker (Compose v2), [uv](https://docs.astral.sh/uv/), GNU make
(Windows: `winget install ezwinports.make`).

```sh
make init     # creates .env with random local secrets
make up       # postgres, qdrant, api; waits until healthy
make seed     # demo users
make check    # lint, mypy, all tests
```

Try it (password is `DEMO_USER_PASSWORD` in `.env`):

```sh
curl -s -X POST localhost:8000/auth/login -d "username=henry@corp.example&password=<DEMO_USER_PASSWORD>"
curl -s localhost:8000/me -H "Authorization: Bearer <access_token>"
```

Interactive API docs: http://localhost:8000/docs. Demo users and the permission matrix:
[docs/RBAC.md](docs/RBAC.md).

## Licence

MIT
