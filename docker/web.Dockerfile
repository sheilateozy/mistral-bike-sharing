# syntax=docker/dockerfile:1
# The activity page's image: the built page and the read-only web server, nothing else
# runs in it. Build it from the repo root:
#   docker buildx build --platform linux/amd64 -f docker/web.Dockerfile .
# Every base image is pinned by digest, so a rebuild can't silently pick up a different one.

FROM ghcr.io/astral-sh/uv:0.13.14@sha256:c27ad011934a5ce853963fef628d402706dac38f6621bf9ccdae416e8fb225e8 AS uv

# --- Stage 1: build the page (HTML, scripts, styles) from frontend/ ---
FROM node:26-trixie-slim@sha256:d1bc497dd8ceb2b022365a924f667bca16d1cfe64079911ede70f426a8346818 AS page

WORKDIR /frontend

# Packages first, from the lock file alone, so this layer is rebuilt only when it changes.
COPY frontend/package.json frontend/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm \
    npm ci --no-audit --no-fund

COPY frontend ./
RUN npm run build

# --- Stage 2: install the libraries, the web server and our package into /app/.venv ---
FROM python:3.14-slim-trixie@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e AS builder

COPY --from=uv /uv /bin/uv

# Compile Python files at build time (faster start), copy files instead of linking to
# the build cache, skip dev tools, add the `web` group (FastAPI and its server), and
# use this image's own Python.
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_DEV=1 \
    UV_PYTHON_DOWNLOADS=0

WORKDIR /app

RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-install-project --no-editable --group web

COPY pyproject.toml uv.lock ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-editable --group web

# --- Stage 3: the image that runs. No uv, no Node, no source tree. ---
FROM python:3.14-slim-trixie@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e

RUN groupadd --system --gid 10001 velib \
    && useradd --system --uid 10001 --gid velib --no-create-home velib

WORKDIR /app

COPY --from=builder /app/.venv /app/.venv
COPY --from=page /frontend/dist /app/page

# WEB_FRONTEND_BUILD tells the server where the page is (src/velib/web/main.py).
# Cloud Run sets PORT; 8080 is its default and this image's when run by hand.
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    WEB_FRONTEND_BUILD=/app/page \
    PORT=8080

USER 10001:10001

# One server process, so one pool: the page's connection cap (src/velib/web/databases.py)
# is per process. Cloud Run's front end is the only thing that reaches the container,
# so its forwarded headers (https) are trusted. No `server:` header names the software.
# A shell runs it only to read $PORT; `exec` hands it the process, so it gets SIGTERM.
CMD ["sh", "-c", "exec uvicorn velib.web.asgi:app --host 0.0.0.0 --port \"$PORT\" --proxy-headers --forwarded-allow-ips '*' --no-server-header"]
