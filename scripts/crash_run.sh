#!/usr/bin/env bash
# One new run on this machine from start to finish: start a separate stack in a temporary folder, place the order with
# the stand-in model, kill the worker right after line 123 was sent, let a new worker finish the same run, replay its
# record, run the database tests, draw the pages in a headless browser (after npm ci), and stop everything again.
# Needs Redis, Relate and Dapr (scripts/stack.sh doctor), no key. It took a little over three minutes when it was written.
#   scripts/crash_run.sh              # LA_PORT_OFFSET moves its ports (default 3100, beside a stack that is already up)
#   KEEP=1 scripts/crash_run.sh       # keeps the temporary folder and prints where it is
set -euo pipefail
cd "$(dirname "$0")/.."
py="${PYTHON:-.venv/bin/python}"
command -v "$py" >/dev/null || py=python3
tmp="$(mktemp -d)"
export LA_RUNS_DIR="$tmp/runs" LA_RELATE_AUTH_FILE="$tmp/logins/relate.auth" LA_PORT_OFFSET="${LA_PORT_OFFSET:-3100}"
export LA_WEEK_S="${LA_WEEK_S:-10}"
# no model for any job, and no key to reach one with (the list is settings.MODEL_SETTINGS)
paid="$("$py" -c 'from lookagain import settings; print(*settings.MODEL_SETTINGS)')"
# shellcheck disable=SC2086   # a list of names
unset $paid NASIKO_OTLP_ENDPOINT
finish() {
  code=$?
  scripts/stack.sh down || code=1
  if [ "$code" -ne 0 ] || [ -n "${KEEP:-}" ]; then echo "records and logs: $tmp"; else rm -rf "$tmp"; fi
  exit "$code"
}
trap finish EXIT
scripts/stack.sh up
# shellcheck disable=SC1091   # port numbers, written by the line above
. "$tmp/runs/ports.sh"
"$py" -m lookagain.harness --mode look_again --run crash-run
"$py" -m lookagain.replay crash-run --supplier-saved
"$py" scripts/verify_checks.py crash-run
LA_TEST_RELATE=1 "$py" -m pytest -q -rs -p no:cacheprovider tests/test_core_relate.py
if [ -d node_modules ] && [ -n "$("$py" scripts/browser.py)" ]; then
  npm run --silent test:browser
else
  echo "NOT RUN: the pages in a headless browser (npm ci, npx playwright-core install chromium-headless-shell)"
fi
echo "crash run: the order finished after the crash, nothing was sent twice, the record replays"
