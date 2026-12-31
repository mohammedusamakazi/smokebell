#!/usr/bin/env bash
# DocChase's own Compose file and demo settings, plus SmokeBell's additions.
set -euo pipefail
cd "$(dirname "$0")/.."
export SMOKEBELL_DIR=$PWD SMOKEBELL_WORK=$PWD/.local/work
exec docker compose --env-file apps/docchase/versions.env --env-file apps/docchase/deploy/compose/demo.env \
  --env-file versions.env -f apps/docchase/deploy/compose/compose.yaml -f testbed/compose.yaml \
  --profile demo "$@"
