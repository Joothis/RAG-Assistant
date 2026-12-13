# Single entry point. Recipes only call uv and docker compose, so they work from
# PowerShell/cmd (GNU make for Windows) and from bash (Linux, macOS, CI).

BACKEND := backend
UV := uv run --project $(BACKEND)

.PHONY: help init up down logs ps seed migrate corpus ingest ingest-report lint fmt typecheck test test-unit test-security check

help:
	@echo "init           create .env with random local secrets (never overwrites)"
	@echo "up             build and start postgres, qdrant and api; waits until healthy"
	@echo "seed           create or reset the demo users"
	@echo "corpus         generate the synthetic demo corpus into corpus/generated"
	@echo "ingest         ingest corpus/generated through the api container"
	@echo "ingest-report  show the per-file report of the last ingestion run"
	@echo "down           stop the stack (data volumes are kept)"
	@echo "logs           follow api logs"
	@echo "lint           ruff lint and format check"
	@echo "fmt            apply ruff formatting and safe fixes"
	@echo "typecheck      mypy --strict"
	@echo "test-unit      unit tests (nothing needs to be running)"
	@echo "test           all tests (needs 'make up')"
	@echo "test-security  security suite only (needs 'make up')"
	@echo "check          lint + typecheck + all tests"

init:
	$(UV) python scripts/init_env.py

up:
	docker compose up -d --build --wait

down:
	docker compose down

logs:
	docker compose logs -f api

ps:
	docker compose ps

seed:
	docker compose exec api rag-seed

migrate:
	docker compose exec api alembic upgrade head

corpus:
	$(UV) python corpus/generate.py

ingest:
	docker compose exec api rag-ingest run /corpus

ingest-report:
	docker compose exec api rag-ingest events

lint:
	cd $(BACKEND) && uv run ruff check . ../corpus --config pyproject.toml && uv run ruff format --check . ../corpus --config pyproject.toml

fmt:
	cd $(BACKEND) && uv run ruff format . ../corpus --config pyproject.toml && uv run ruff check --fix . ../corpus --config pyproject.toml

typecheck:
	cd $(BACKEND) && uv run mypy

test-unit:
	cd $(BACKEND) && uv run pytest tests/unit

test:
	cd $(BACKEND) && uv run pytest

test-security:
	cd $(BACKEND) && uv run pytest -m security

check: lint typecheck test

# --- Web UI (frontend/). Needs Node 24; each target first installs the locked deps (npm ci). ---
.PHONY: web-dev web-build web-lint
WEB := frontend

web-dev:
	cd $(WEB) && npm ci --no-audit --no-fund && npm run dev

web-build:
	cd $(WEB) && npm ci --no-audit --no-fund && npm run build

web-lint:
	cd $(WEB) && npm ci --no-audit --no-fund && npm run lint && npm run typecheck && npm test
