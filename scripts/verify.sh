#!/usr/bin/env bash
# Check everything this repository claims, from the committed files alone: no accounts, no running services, no keys.
#   scripts/verify.sh             # every check; ends with ALL CHECKS PASSED (N), or names what failed or did not run
#   scripts/verify.sh --quick     # static checks and tests only
#   scripts/verify.sh --list      # every check, also the ones that need an account or a person
# The checks are in tests/cases.toml; scripts/verify.py runs them and writes runs/verify/<time>/report.json.
set -euo pipefail
cd "$(dirname "$0")/.."
py="${PYTHON:-}"
if [ -z "$py" ]; then if [ -n "${VIRTUAL_ENV:-}" ]; then py=python; elif [ -x .venv/bin/python ]; then py=.venv/bin/python; else py=python3; fi; fi
exec "$py" scripts/verify.py "$@"
