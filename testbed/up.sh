#!/usr/bin/env bash
# Starts the app exactly as released, with a stand-in model and SmokeBell's monitoring around it.
# Usage: [SMOKEBELL_APP=claimmend] testbed/up.sh <items> <unusual share> <ordinary items first>
# For throwaway machines only: it needs Docker and the app's source in apps/<app>.
set -euo pipefail
cd "$(dirname "$0")/.."
export SMOKEBELL_DIR=$PWD SMOKEBELL_WORK=$PWD/.local/work SMOKEBELL_APP=${SMOKEBELL_APP:-docchase}
. ./versions.env
case $SMOKEBELL_APP in
  docchase) expected=$DOCCHASE_COMMIT generator=simulator script=make_documents.py services="app worker simulator" ;;
  claimmend) expected=$CLAIMMEND_COMMIT generator=app script=make_notes.py services="app worker" ;;
  *) echo "unknown app $SMOKEBELL_APP" >&2; exit 1 ;;
esac
actual=$(git -C "apps/$SMOKEBELL_APP" rev-parse HEAD)
[ "$actual" = "$expected" ] || { echo "apps/$SMOKEBELL_APP is at $actual, expected $expected" >&2; exit 1; }

rm -rf "$SMOKEBELL_WORK" && mkdir -p "$SMOKEBELL_WORK"/{config,his/{outbox/{claims,notes},staging}}
chmod -R 777 "$SMOKEBELL_WORK"
compose() { testbed/compose.sh "$@"; }

docker build -q -t smokebell:test . &
compose build -q app "$generator"
wait %1
compose run --rm --no-deps -T -v "$SMOKEBELL_DIR/testbed:/testbed:ro" -v "$SMOKEBELL_WORK:/work" "$generator" \
  python "/testbed/$script" --count "$1" --unusual-share "$2" --unusual-from "$3" --out /work

mkdir -p "$SMOKEBELL_WORK/monitoring"
cp testbed/alertmanager.yaml "$SMOKEBELL_WORK/monitoring/alertmanager.yml"
# shellcheck disable=SC2086
compose up -d --wait $services ollama standin
if [ "$SMOKEBELL_APP" = docchase ]; then
  compose exec -T app python -m app.seed scenario /dev/stdin < "$SMOKEBELL_WORK/scenario.yaml"
fi
compose exec -T postgres psql -q -v ON_ERROR_STOP=1 -U "$SMOKEBELL_APP" -d "$SMOKEBELL_APP" \
  < "testbed/reader-$SMOKEBELL_APP.sql"
compose --profile monitoring up -d exporter inbox alertmanager prometheus
