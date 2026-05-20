# syntax=docker/dockerfile:1.6
#
# hacklaen/opus-mt — self-hosted OPUS-MT inference container.
#
# Published image: docker.io/hacklaen/opus-mt
# This directory is the release build context for Docker Hub publication.
# See README.md in this directory for usage and API documentation.
#
FROM python:3.12-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HF_HOME=/models/.hf-cache \
    TRANSFORMERS_CACHE=/models/.hf-cache

# Minimal build deps for sentencepiece wheel fallback. The slim image
# pulls them only at install time; they stay in the image to keep
# rebuilds fast on architectures without prebuilt wheels.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential \
        ca-certificates \
        curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/opus-mt

COPY requirements.txt ./
RUN pip install -r requirements.txt

COPY app/ ./app/

# Non-root user; /models is the bind-mount target and must be writable
# at runtime. When mounting a host directory, chown it to UID 1100
# (or set permissive write perms) before starting the container.
RUN useradd --system --uid 1100 --home-dir /opt/opus-mt opusmt \
    && mkdir -p /models \
    && chown -R opusmt:opusmt /opt/opus-mt /models
USER opusmt

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/health || exit 1

# OCI image labels — surfaced on Docker Hub and by `docker inspect`.
LABEL org.opencontainers.image.title="OPUS-MT Inference Server" \
    org.opencontainers.image.description="Standalone self-hosted OPUS-MT translation server with a LibreTranslate-compatible HTTP API." \
      org.opencontainers.image.documentation="https://hub.docker.com/r/hacklaen/opus-mt" \
      org.opencontainers.image.url="https://hub.docker.com/r/hacklaen/opus-mt" \
      org.opencontainers.image.vendor="hacklaen" \
      org.opencontainers.image.licenses="GPL-2.0-or-later"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
