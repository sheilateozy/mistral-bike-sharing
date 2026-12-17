# syntax=docker/dockerfile:1
# The light image: the collector, the database migrations, and the hourly agent job
# with its score writer and judges.
# Build it from the repo root:
#   docker buildx build --platform linux/amd64 -f docker/light.Dockerfile .
# Every base image is pinned by digest, so a rebuild can't silently pick up a different one.

FROM ghcr.io/astral-sh/uv:0.13.14@sha256:c27ad011934a5ce853963fef628d402706dac38f6621bf9ccdae416e8fb225e8 AS uv

# --- Stage 1: install the libraries and our package into /app/.venv ---
FROM python:3.14-slim-trixie@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e AS builder

COPY --from=uv /uv /bin/uv

# Compile Python files at build time (faster start), copy files instead of
# linking to the build cache, skip dev tools, and use this image's own Python.
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_DEV=1 \
    UV_PYTHON_DOWNLOADS=0

WORKDIR /app

# Libraries first, from the lock file alone. This layer is rebuilt only when
# uv.lock changes, not on every code change.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-install-project --no-editable

# Then our own code, installed as a normal package (not a link back to src/).
COPY pyproject.toml uv.lock ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-editable

# --- Stage 2: the image that runs. No uv, no build cache, no source tree. ---
FROM python:3.14-slim-trixie@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e

# An unprivileged user. The Kubernetes files run the container as this ID.
RUN groupadd --system --gid 10001 velib \
    && useradd --system --uid 10001 --gid velib --no-create-home velib

WORKDIR /app

COPY --from=builder /app/.venv /app/.venv

# What `alembic upgrade head` needs: its settings and the numbered change files.
COPY pyproject.toml alembic.ini ./
COPY migrations ./migrations

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1

USER 10001:10001

CMD ["velib-collector"]
