#!/usr/bin/env bash
# shellcheck disable=SC1090   # the key file is outside the repository
# Run a self-hosted Nasiko server (its open-source Docker Compose stack) for the run's traces.
#
#   scripts/nasiko.sh                 # first start builds the server image (several minutes)
#   export NASIKO_OTLP_ENDPOINT=http://127.0.0.1:4318/v1/traces
#
# The worker sends every span to Nasiko's OpenTelemetry Collector as it happens; the
# harness sends the root, the worker-boot spans and anything a killed worker had not sent
# yet when the run ends. Dashboard: http://localhost:8080, user admin; the password is
# generated on first start and kept in runs/nasiko.auth (python -m lookagain.nasiko reads it).
# Every port is bound to 127.0.0.1, so nothing in the stack is reachable from the network.
# Nasiko Cloud works too: point NASIKO_OTLP_ENDPOINT and NASIKO_URL at your workspace.
#
# Model calls and memory reads through Nasiko (its LLM router and MCP gateway):
#   scripts/nasiko.sh converter       # start the fal converter on 127.0.0.1:8790 (lookagain/fal_openai.py)
#   python -m lookagain.nasiko setup  # register provider + connector, write runs/nasiko-llm.json, runs/nasiko-mcp.json
#   export LA_MODEL_VIA=nasiko        # model.py posts to {NASIKO_URL}/v1/chat/completions
#   (memory.py goes through the gateway by itself once runs/nasiko-mcp.json exists; LA_MEMORY_VIA=direct turns it off)
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$PWD"

if [ "${1:-}" = converter ]; then
  # The OpenAI-compatible converter Nasiko's router calls as a custom provider. It needs the
  # FAL key (FAL_KEY or FAL_KEY_B64) in its environment; its shared secret is runs/fal-openai.secret.
  set +eu; set -a; source ~/.hermes/.env 2>/dev/null; set +a; set -eu   # the file is not written for set -eu
  mkdir -p runs/logs
  port="${LA_FAL_OPENAI_PORT:-8790}"
  if curl -fsS "http://127.0.0.1:$port/health" >/dev/null 2>&1; then echo "converter already up on :$port"; exit 0; fi
  nohup ~/.local/run_ipv4.sh .venv/bin/python -m lookagain.fal_openai >runs/logs/fal-openai.log 2>&1 &
  echo $! > runs/fal-openai.pid
  for _ in $(seq 1 30); do
    curl -fsS "http://127.0.0.1:$port/health" >/dev/null 2>&1 && { echo "converter up on 127.0.0.1:$port"; exit 0; }
    sleep 1
  done
  echo "converter did not start; see runs/logs/fal-openai.log" >&2; exit 1
fi
DIR="${NASIKO_DIR:-.nasiko}"
REV="${NASIKO_REV:-983e218}"
[ -d "$DIR/.git" ] || git clone -q https://github.com/Nasiko-Labs/nasiko "$DIR"
git -C "$DIR" checkout -q "$REV"
mkdir -p runs
cd "$DIR"

# Replace the demo secrets of .env.example before the first boot (Nasiko's own instruction).
if [ ! -f .env ]; then
  (umask 077
   pw="$(openssl rand -hex 16)"
   sed -e "s|^SECRETS_ENCRYPTION_KEY=.*|SECRETS_ENCRYPTION_KEY=$(openssl rand -base64 32)|" \
       -e "s|^JWT_SECRET=.*|JWT_SECRET=$(openssl rand -base64 48 | tr -d '\n')|" \
       -e "s|^AGENT_JWT_SECRET=.*|AGENT_JWT_SECRET=$(openssl rand -base64 48 | tr -d '\n')|" \
       -e "s|^ADMIN_USERNAME=.*|ADMIN_USERNAME=admin|" \
       -e "s|^ADMIN_PASSWORD=.*|ADMIN_PASSWORD=$pw|" .env.example > .env
   printf 'admin:%s\n' "$pw" > "$ROOT/runs/nasiko.auth")
fi

# Bind every published port to this machine only.
cat > docker-compose.override.yml <<'YAML'
services:
  postgres: { ports: !override ["127.0.0.1:5432:5432"] }
  redis: { ports: !override ["127.0.0.1:6379:6379"] }
  rustfs: { ports: !override ["127.0.0.1:9000:9000"] }
  otel-collector: { ports: !override ["127.0.0.1:4317:4317", "127.0.0.1:4318:4318"] }
  tempo: { ports: !override ["127.0.0.1:3200:3200"] }
  loki: { ports: !override ["127.0.0.1:3100:3100"] }
  server:
    ports: !override ["127.0.0.1:8080:8080"]
    # The gateway reaches Relate's read-only MCP server on this Mac (host.docker.internal:7688),
    # a private address it refuses unless this is set. Every port is local-only, so nothing
    # outside this machine can register a connector here.
    # MCP_TOOL_SEARCH_MODE=none: the gateway lists a connector's real tools (prefixed), not only
    # its search meta-tools, so memory.py can check that Relate offers nothing but the two reads.
    environment: { MCP_ALLOW_PRIVATE_URLS: "true", MCP_TOOL_SEARCH_MODE: "none" }
YAML
docker compose up -d --build
for _ in $(seq 1 120); do
  curl -fsS http://127.0.0.1:8080/health >/dev/null 2>&1 && { echo "Nasiko is up on http://localhost:8080"; exit 0; }
  sleep 2
done
echo "Nasiko did not answer on :8080 yet; see: docker compose -f $DIR/docker-compose.yml logs server" >&2
exit 1
