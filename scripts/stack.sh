#!/usr/bin/env bash
# Start, check and stop the local services (Relate, Redis, Dapr, the simulated supplier).
#   scripts/stack.sh [up | down | restart-dapr | status | doctor | seed | reset]     # details: scripts/stack.py, LOCAL_DEV.md
#   LA_TARGET=catalyst scripts/stack.sh up                            # Diagrid Catalyst runs the workflow engine
set -euo pipefail
cd "$(dirname "$0")/.."
py="${PYTHON:-.venv/bin/python}"
command -v "$py" >/dev/null || py=python3
exec "$py" scripts/stack.py "$@"
