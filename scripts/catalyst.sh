#!/usr/bin/env bash
# Run a command against Diagrid Catalyst instead of the local sidecar.
#
#   diagrid login                                   # once
#   LA_TARGET=catalyst scripts/stack.sh             # Relate and the simulated supplier only
#   scripts/catalyst.sh python -m lookagain.harness --mode look_again --run c-look_again
#
# `diagrid dev run` creates the project and the app identity on first use and starts the
# command with DAPR_GRPC_ENDPOINT, DAPR_HTTP_ENDPOINT, DAPR_API_TOKEN and DAPR_APP_ID set.
# The harness starts and kills its workers as child processes, so every worker it starts,
# before and after the crash, runs under that same project and app identity.
set -euo pipefail
cd "$(dirname "$0")/.."
PROJECT="${LA_DIAGRID_PROJECT:-look-again}"
APP_ID="${LA_DIAGRID_APP_ID:-look-again}"
exec diagrid dev run --project "$PROJECT" --id "$APP_ID" --approve -y -e "LA_DIAGRID_PROJECT=$PROJECT" -- "$@"
