#!/usr/bin/env bash
#
# publish.sh — build and push hacklaen/opus-mt to Docker Hub.
#
# Prerequisites (one-time):
#   1) docker login                    # interactive; uses ~/.docker/config.json
#   2) docker buildx create --use --name opus-mt-builder   # multi-arch builder
#   3) (optional) install docker-pushrm to sync README.md to Docker Hub:
#        https://github.com/christian-korneck/docker-pushrm
#
# Usage:
#   ./publish.sh               # builds + pushes :latest and the version tag
#   VERSION=1.1.1 ./publish.sh # override the semver tag
#   PLATFORMS=linux/amd64 ./publish.sh  # single-arch (faster on CI)
#
set -euo pipefail

IMAGE="hacklaen/opus-mt"
VERSION="${VERSION:-1.1.0}"
PLATFORMS="${PLATFORMS:-linux/amd64,linux/arm64}"

cd "$(dirname "$0")"

echo ">>> Building and pushing ${IMAGE}:${VERSION} (${PLATFORMS})"
docker buildx build \
    --platform "${PLATFORMS}" \
    --tag "${IMAGE}:latest" \
    --tag "${IMAGE}:${VERSION}" \
    --label "org.opencontainers.image.version=${VERSION}" \
    --label "org.opencontainers.image.revision=$(git rev-parse --short HEAD 2>/dev/null || echo unknown)" \
    --label "org.opencontainers.image.created=$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    --push \
    .

# Sync the long description (README.md) to Docker Hub.
# Requires `docker-pushrm` to be installed as a docker CLI plugin.
if docker pushrm --help >/dev/null 2>&1; then
    echo ">>> Syncing README.md to https://hub.docker.com/r/${IMAGE}"
    docker pushrm "${IMAGE}"
else
    echo ">>> Skipping README sync (docker-pushrm not installed)."
    echo "    Install: https://github.com/christian-korneck/docker-pushrm"
    echo "    Or paste README.md manually on Docker Hub."
fi

echo ">>> Done."
