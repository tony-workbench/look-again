#!/usr/bin/env bash
# Start the local stack: Relate (graph), Redis (workflow state), Dapr placement + scheduler +
# sidecar, the simulated supplier. The worker is started and killed by the harness.
#
#   scripts/stack.sh            # local Dapr sidecar
#   LA_TARGET=catalyst scripts/stack.sh
#                               # Diagrid Catalyst runs the workflow engine: no local Redis,
#                               # placement, scheduler or sidecar (see scripts/catalyst.sh)
set -euo pipefail
cd "$(dirname "$0")/.."
DAPR_BIN="${DAPR_BIN:-$HOME/.dapr/bin}"
TARGET="${LA_TARGET:-local}"
PY="${PYTHON:-python3}"
mkdir -p runs/logs runs/etcd
export NO_PROXY="127.0.0.1,localhost${NO_PROXY:+,$NO_PROXY}" no_proxy="127.0.0.1,localhost${no_proxy:+,$no_proxy}"
up() { (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }

# Relate: one writer process owns runs/graph (Bolt for the workflow, HTTP for the audit
# page). A second, read-only process tails the same store and serves it over MCP, so an
# agent can read the run's memory without being able to change it.
if [ ! -s runs/relate.auth ]; then
  (umask 077; python3 -c "import secrets; print('lookagain:' + secrets.token_hex(16))" > runs/relate.auth)
fi
up 7687 || (RELATE_AUTH="$(cat runs/relate.auth)" nohup relate serve --database runs/graph \
              --bolt 7687 --http 7474 > runs/logs/relate.log 2>&1 &)
for i in $(seq 1 40); do up 7687 && break; sleep 0.25; done
up 7688 || (RELATE_AUTH="$(cat runs/relate.auth)" nohup relate serve --database runs/graph \
              --read-only=live --mcp 7688 > runs/logs/relate-mcp.log 2>&1 &)

if [ "$TARGET" = "local" ]; then
  up 6380  || (redis-server --port 6380 --save "" --appendonly no --daemonize yes >/dev/null)
  up 50005 || (nohup "$DAPR_BIN/placement" --port 50005 --healthz-port 58080 --metrics-port 59090 > runs/logs/placement.log 2>&1 &)
  up 50006 || (nohup "$DAPR_BIN/scheduler" --port 50006 --healthz-port 58081 --metrics-port 59092 --etcd-data-dir runs/etcd \
                  --override-broadcast-host-port 127.0.0.1:50006 > runs/logs/scheduler.log 2>&1 &)
  sleep 2
  up 50001 || (nohup "$DAPR_BIN/daprd" --app-id look-again --dapr-grpc-port 50001 --dapr-http-port 3500 \
                  --placement-host-address 127.0.0.1:50005 --scheduler-host-address 127.0.0.1:50006 \
                  --resources-path components --log-level ${DAPR_LOG_LEVEL:-warn} --metrics-port 59091 --dapr-internal-grpc-port 50011 > runs/logs/daprd.log 2>&1 &)
fi
# The supplier sends its order acknowledgements through Dapr pub/sub. On Catalyst it runs as its
# own app identity (supplier) so it can publish to the project's managed pub/sub component.
if [ "$TARGET" = "catalyst" ]; then
  up 8701 || (nohup diagrid dev run --project "${LA_DIAGRID_PROJECT:-look-again}" --id supplier --approve -y \
                -- "$PY" -m lookagain.distributor > runs/logs/distributor.log 2>&1 &)
  for i in $(seq 1 120); do up 8701 && break; sleep 0.5; done
else
  up 8701 || (nohup "$PY" -m lookagain.distributor > runs/logs/distributor.log 2>&1 &)
fi

ports="7687 7474 7688 8701"
[ "$TARGET" = "local" ] && ports="$ports 6380 50005 50006 50001"
for p in $ports; do
  for i in $(seq 1 40); do up $p && break; sleep 0.25; done
  up $p && echo "port $p up" || echo "port $p DOWN"
done
