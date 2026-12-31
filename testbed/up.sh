#!/usr/bin/env bash
# Starts DocChase exactly as released, with a stand-in model and SmokeBell's monitoring around it.
# Usage: testbed/up.sh <documents> <unusual share> <ordinary documents first>
# For throwaway machines only: it needs Docker and DocChase's source in apps/docchase.
set -euo pipefail
cd "$(dirname "$0")/.."
export SMOKEBELL_DIR=$PWD SMOKEBELL_WORK=$PWD/.local/work
. ./versions.env
actual=$(git -C apps/docchase rev-parse HEAD)
[ "$actual" = "$DOCCHASE_COMMIT" ] || { echo "apps/docchase is at $actual, expected $DOCCHASE_COMMIT" >&2; exit 1; }

rm -rf "$SMOKEBELL_WORK" && mkdir -p "$SMOKEBELL_WORK" && chmod 777 "$SMOKEBELL_WORK"
compose() { testbed/compose.sh "$@"; }

docker build -q -t smokebell:test . &
compose build -q app simulator
wait %1
compose run --rm --no-deps -T -v "$SMOKEBELL_DIR/testbed:/testbed:ro" -v "$SMOKEBELL_WORK:/work" simulator \
  python /testbed/make_documents.py --count "$1" --unusual-share "$2" --unusual-from "$3" --out /work

mkdir -p "$SMOKEBELL_WORK/monitoring"
cp testbed/alertmanager.yaml "$SMOKEBELL_WORK/monitoring/alertmanager.yml"
compose up -d --wait app worker simulator ollama standin
compose exec -T app python -m app.seed scenario /dev/stdin < "$SMOKEBELL_WORK/scenario.yaml"
compose exec -T postgres psql -q -v ON_ERROR_STOP=1 -U docchase -d docchase < testbed/reader.sql
compose --profile monitoring up -d exporter inbox alertmanager prometheus
