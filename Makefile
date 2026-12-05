# Development helpers. `make help` lists the targets.

.PHONY: help install services services-down test lint format check repos openapi frontend-check

# The throwaway PostgreSQL and Redis from docker-compose.test.yml. The
# credentials are for those containers only, which listen on 127.0.0.1 and
# keep their data in memory.
TEST_DATABASE_URL ?= postgresql://task_factory:task_factory@127.0.0.1:54330/task_factory_test
TEST_REDIS_URL ?= redis://127.0.0.1:63800/0
export TEST_DATABASE_URL
export TEST_REDIS_URL

help:
	@echo "make install        Install all dependencies into .venv, platform included"
	@echo "make services       Start the throwaway PostgreSQL and Redis the tests use"
	@echo "make services-down  Stop them"
	@echo "make test           Run the Python tests (starts the services first)"
	@echo "make lint           Lint and check formatting, without changing files"
	@echo "make format         Fix lint findings and reformat"
	@echo "make check          Everything CI runs for Python: lint, format check, tests"
	@echo "make openapi        Rewrite frontend/openapi.json from the API"
	@echo "make frontend-check Everything CI runs for the frontend"
	@echo "make repos          Fetch the two development repositories into .factory/repos"

install:
	uv sync --extra platform

services:
	docker compose -f docker-compose.test.yml up -d --wait

services-down:
	docker compose -f docker-compose.test.yml down

# The engine's tests need no services. The platform's need PostgreSQL, and are
# skipped (locally) without it, so the services are started first.
test: services
	uv run --extra platform pytest

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff check --fix .
	uv run ruff format .

# The same gates as .github/workflows/ci.yml, so a failure costs seconds here
# and not a CI round trip.
check: lint test

# The frontend's types are generated from this file; a test fails if it is out
# of date.
openapi:
	uv run --extra platform python -m task_factory.server.openapi frontend/openapi.json

# Lint, type check, tests and build for the frontend, as CI runs them.
frontend-check:
	cd frontend && pnpm install --frozen-lockfile && pnpm gen:api && pnpm check && pnpm build

repos:
	./dev_tools/fetch_test_repos.sh
