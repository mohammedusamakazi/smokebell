#!/usr/bin/env bash
# The app's own Compose file and demo settings, plus SmokeBell's additions. SMOKEBELL_APP picks the app.
set -euo pipefail
cd "$(dirname "$0")/.."
export SMOKEBELL_DIR=$PWD SMOKEBELL_WORK=$PWD/.local/work SMOKEBELL_APP=${SMOKEBELL_APP:-docchase}
extra=()
if [ "$SMOKEBELL_APP" = claimmend ]; then
  export CLAIMMEND_HIS_DIR=$SMOKEBELL_WORK/his CLAIMMEND_CONFIG_SOURCE=$SMOKEBELL_WORK/config
  extra=(-f testbed/compose-claimmend.yaml)
fi
app=apps/$SMOKEBELL_APP
exec docker compose --env-file "$app/versions.env" --env-file "$app/deploy/compose/demo.env" \
  --env-file versions.env -f "$app/deploy/compose/compose.yaml" -f testbed/compose.yaml "${extra[@]}" \
  --profile demo "$@"
