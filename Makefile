# Single entry point. Recipes only call uv and docker compose, so they work from
# PowerShell/cmd (GNU make for Windows) and from bash (Linux, macOS, CI).

BACKEND := backend
UV := uv run --project $(BACKEND)

.PHONY: help init up down logs ps seed migrate lint fmt typecheck test test-unit test-security check

help:
	@echo "init           create .env with random local secrets (never overwrites)"
	@echo "up             build and start postgres, qdrant and api; waits until healthy"
	@echo "seed           create or reset the demo users"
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

lint:
	cd $(BACKEND) && uv run ruff check . && uv run ruff format --check .

fmt:
	cd $(BACKEND) && uv run ruff format . && uv run ruff check --fix .

typecheck:
	cd $(BACKEND) && uv run mypy

test-unit:
	cd $(BACKEND) && uv run pytest tests/unit

test:
	cd $(BACKEND) && uv run pytest

test-security:
	cd $(BACKEND) && uv run pytest -m security

check: lint typecheck test
