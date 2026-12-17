# syntax=docker/dockerfile:1
# The forecast image: Timestral, PyTorch (CPU only) and the forecast back-fill.
# Built in Cloud Build by docker/forecast.cloudbuild.yaml (scripts/release/forecast_backfill.sh
# starts it), not on a laptop: see deploy/forecast-backfill/README.md. Same layout as light.Dockerfile. Every base image is pinned by digest, so a
# rebuild can't silently pick up a different one.

FROM ghcr.io/astral-sh/uv:0.13.14@sha256:c27ad011934a5ce853963fef628d402706dac38f6621bf9ccdae416e8fb225e8 AS uv

# --- Stage 1: install the libraries, our package and Timestral's weights ---
FROM python:3.14-slim-trixie@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e AS builder

# uv fetches Timestral from its Git repository, so this stage needs git. uv.lock
# pins Timestral to one commit, so git's own version can't change what is installed,
# and git never reaches the final image.
# hadolint ignore=DL3008 # git's version doesn't affect the build: uv.lock pins the commit
RUN apt-get update \
    && apt-get install --yes --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

COPY --from=uv /uv /bin/uv

# Compile Python files at build time (faster start), copy files instead of
# linking to the build cache, skip dev tools, and use this image's own Python.
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_DEV=1 \
    UV_PYTHON_DOWNLOADS=0

WORKDIR /app

# Libraries first, from the lock file alone, with the two extra groups the
# back-fill needs: forecast (Timestral, PyTorch, NumPy) and backfill (PyArrow).
# This layer is rebuilt only when uv.lock changes, not on every code change.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-install-project --no-editable --group forecast --group backfill

# Then our own code, installed as a normal package (not a link back to src/).
COPY pyproject.toml uv.lock ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-editable --group forecast --group backfill

# Timestral's weights go into the image, not onto each pod at start. Each pod
# would otherwise download 837 MB from the Hugging Face Hub before its first
# forecast, and a run would depend on the Hub being up. The model's repo and
# revision come from forecaster.load_model(), the same call the back-fill makes,
# so the image holds exactly the weights the code asks for. The cache mount keeps
# the download between local builds; `cp -a` keeps the cache's links intact.
# `chmod a+rX`: the Hub writes some cache files readable by their owner only
# (root here), and the pod runs as user 10001, which then logs "Permission denied"
# for them. Everyone may read, nobody but root may write.
RUN --mount=type=cache,target=/root/.cache/huggingface \
    HF_HOME=/root/.cache/huggingface /app/.venv/bin/python -c \
    "from velib.forecast.model import forecaster; forecaster.load_model()" \
    && mkdir -p /opt/hf \
    && cp -a /root/.cache/huggingface/hub /opt/hf/hub \
    && chmod -R a+rX /opt/hf

# --- Stage 2: the image that runs. No uv, no git, no build cache, no source tree. ---
FROM python:3.14-slim-trixie@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e

# An unprivileged user. The Kubernetes files run the container as this ID.
RUN groupadd --system --gid 10001 velib \
    && useradd --system --uid 10001 --gid velib --no-create-home velib

WORKDIR /app

COPY --from=builder /app/.venv /app/.venv
# Owned by root, readable by everyone, writable by no one else: nothing at run time
# changes the weights.
COPY --from=builder /opt/hf /opt/hf

# HF_HUB_OFFLINE: read the weights baked in above and never call the Hub.
# HOME and the temp folder point at /tmp, the one writable folder (the Kubernetes
# files mount it; the rest of the file system is read-only).
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    HF_HOME=/opt/hf \
    HF_HUB_OFFLINE=1 \
    HOME=/tmp

USER 10001:10001

CMD ["python", "-m", "velib.forecast.jobs.backfill", "--help"]
