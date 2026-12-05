# One image for the API, the workers and the scheduler: the same code, started
# with different commands (docker-compose.yml). The frontend has its own image
# in frontend/Dockerfile.

FROM python:3.12-slim AS base

# uv, pinned to the minor version the lock file was made with, so the image
# resolves exactly what CI tested.
COPY --from=ghcr.io/astral-sh/uv:0.10 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"

# What the workers need to run the engine: git, to clone repositories, and
# the Docker client, to build test images and run test containers on the
# Docker daemon they are pointed at. The client and its build plugin are
# copied from Docker's own image; no daemon is installed here.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY --from=docker:27-cli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=docker:27-cli /usr/local/libexec/docker/cli-plugins/docker-buildx \
    /usr/local/libexec/docker/cli-plugins/docker-buildx

WORKDIR /app

# Dependencies first, in their own layer: it is rebuilt only when the lock
# file changes, not on every source change.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --extra platform --no-install-project

COPY task_factory ./task_factory
COPY alembic ./alembic
COPY alembic.ini ./
RUN uv sync --locked --no-dev --extra platform

# Run as an unprivileged user: nothing the API does needs root.
RUN useradd --system --uid 10001 --home-dir /app app && chown -R app /app
# Where a production worker keeps working copies while a job runs
# (docker-compose.prod.yml mounts a volume here). Made in the image and
# owned by the unprivileged user, so the volume starts out writable by it.
RUN mkdir -p /var/lib/task-factory/work && chown -R app /var/lib/task-factory
USER app

EXPOSE 8000

# Migrations run before the server starts, so the schema always matches the
# code (docs/TDD.md, 10.1).
#
# --proxy-headers with --forwarded-allow-ips='*': the API is never published
# to the outside; only the frontend, on the same private network, reaches it.
# Trusting its X-Forwarded-For is what lets the sign-in attempt limit count
# per real client address instead of treating every user as one.
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn --factory task_factory.server.app:app_from_env --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips='*'"]
