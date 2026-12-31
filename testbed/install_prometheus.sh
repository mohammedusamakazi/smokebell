#!/usr/bin/env bash
# Puts the pinned Prometheus and promtool on the PATH of a GitHub runner, taken from the official image.
set -euo pipefail
cd "$(dirname "$0")/.."
. ./versions.env
bin=${RUNNER_TEMP:?for GitHub runners only}/prometheus
mkdir -p "$bin"
container=$(docker create "$PROMETHEUS_IMAGE")
docker cp -q "$container:/bin/prometheus" "$bin/"
docker cp -q "$container:/bin/promtool" "$bin/"
docker rm "$container" > /dev/null
echo "$bin" >> "$GITHUB_PATH"
"$bin/prometheus" --version | head -1
