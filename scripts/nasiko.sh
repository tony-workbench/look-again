#!/usr/bin/env bash
# Run a self-hosted Nasiko server (its open-source Docker Compose stack) for the run's traces.
#
#   scripts/nasiko.sh                 # first start builds the server image (several minutes)
#   export NASIKO_OTLP_ENDPOINT=http://127.0.0.1:4318/v1/traces
#   scripts/nasiko.sh stop            # stop the server and the converter; the traces stay
#
# The worker sends every span to Nasiko's OpenTelemetry Collector as it happens; the
# harness sends the root, the worker-boot spans and anything a killed worker had not sent
# yet when the run ends. Dashboard: http://localhost:8080, user admin; the password is
# generated on first start and kept in runs/secrets/nasiko.auth. It is used for setup only: this script also makes
# an ordinary user, look-again, that owns the runs and reads them back (runs/secrets/nasiko-user.auth).
# Every port is bound to 127.0.0.1, so nothing in the stack is reachable from the network.
# Nasiko Cloud works too: point NASIKO_OTLP_ENDPOINT and NASIKO_URL at your workspace.
#
# Model calls through Nasiko's LLM router, and memory reads through its MCP gateway:
#   scripts/nasiko.sh converter               # start the fal converter on 127.0.0.1:8790 (lookagain/fal_openai.py)
#   python -m lookagain.nasiko setup          # says what it would register; add --apply to do it
#   export LA_MODEL_VIA=nasiko                # model.py posts to {NASIKO_URL}/v1/chat/completions
# The gateway refuses private addresses, and Relate on this machine is one. LA_NASIKO_PRIVATE_MCP=1 scripts/nasiko.sh
# starts Nasiko with that check off. Without it, memory reads go straight to Relate, which is the default.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$PWD"
mkdir -p runs/logs runs/pids runs/secrets
chmod 700 runs/pids runs/secrets
pidfile=runs/pids/fal-openai.pid

converter_pid() { # the converter this script started, if it still runs
  local pid
  pid="$(cat "$pidfile" 2>/dev/null)" || return 1
  [[ "$(ps -o command= -p "$pid" 2>/dev/null)" == *lookagain.fal_openai* ]] && echo "$pid"
}

if [ "${1:-}" = stop ]; then
  if pid="$(converter_pid)"; then
    kill "$pid"
    for _ in $(seq 1 50); do kill -0 "$pid" 2>/dev/null || break; sleep 0.1; done
    echo "converter stopped"
  fi
  rm -f "$pidfile"
  dir="${NASIKO_DIR:-.nasiko}"
  if [ -f "$dir/docker-compose.override.yml" ] && docker info >/dev/null 2>&1; then
    (cd "$dir" && docker compose stop) && echo "Nasiko stopped; its data stays in Docker volumes"
  fi
  exit 0
fi

if [ "${1:-}" = converter ]; then
  # The OpenAI-compatible converter Nasiko's router calls as a custom provider. It needs the FAL key
  # (FAL_KEY or FAL_KEY_B64) in its environment, or in the file LA_ENV_FILE names (default .env). With a
  # claude-* LA_MODEL it asks the `claude` program signed in here and needs no key.
  env_file="${LA_ENV_FILE:-.env}"
  if [ -f "$env_file" ]; then
    if [ -n "$(find -L "$env_file" -perm +077 2>/dev/null || find -L "$env_file" -perm /077)" ]; then
      echo "$env_file can be read by others on this machine: chmod 600 $env_file" >&2; exit 1
    fi
    set +eu; set -a   # the file is not written for set -eu
    # shellcheck disable=SC1090   # the key file is named at run time
    source "$env_file" 2>/dev/null
    set +a; set -eu
  fi
  port="${LA_FAL_OPENAI_PORT:-8790}"
  if [[ "$(curl -fsS "http://127.0.0.1:$port/health" 2>/dev/null)" == *'"converter"'* ]]; then
    echo "converter already up on 127.0.0.1:$port"; exit 0
  fi
  if (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then
    echo "port $port is held by another program; set LA_FAL_OPENAI_PORT to a free one" >&2; exit 1
  fi
  nohup .venv/bin/python -m lookagain.fal_openai >runs/logs/fal-openai.log 2>&1 &
  echo $! > "$pidfile"
  for _ in $(seq 1 30); do
    curl -fsS "http://127.0.0.1:$port/health" >/dev/null 2>&1 && { echo "converter up on 127.0.0.1:$port; stop it with scripts/nasiko.sh stop"; exit 0; }
    sleep 1
  done
  echo "converter did not start; see runs/logs/fal-openai.log" >&2; exit 1
fi
DIR="${NASIKO_DIR:-.nasiko}"
REV="${NASIKO_REV:-983e2188a75e8e6e20d113b4e02f06aba8421801}"
[ -d "$DIR/.git" ] || git clone -q https://github.com/Nasiko-Labs/nasiko "$DIR"
git -C "$DIR" checkout -q "$REV"
cd "$DIR"

# Replace the demo secrets of .env.example before the first boot (Nasiko's own instruction).
if [ ! -f .env ]; then
  (umask 077
   pw="$(openssl rand -hex 16)"
   # printf is part of the shell and sed reads its commands from it: every program's arguments can be
   # read by other users of this machine, so no secret may be one
   { printf 's|^SECRETS_ENCRYPTION_KEY=.*|SECRETS_ENCRYPTION_KEY=%s|\n' "$(openssl rand -base64 32)"
     printf 's|^JWT_SECRET=.*|JWT_SECRET=%s|\n' "$(openssl rand -base64 48 | tr -d '\n')"
     printf 's|^AGENT_JWT_SECRET=.*|AGENT_JWT_SECRET=%s|\n' "$(openssl rand -base64 48 | tr -d '\n')"
     printf 's|^ADMIN_USERNAME=.*|ADMIN_USERNAME=admin|\n'
     printf 's|^ADMIN_PASSWORD=.*|ADMIN_PASSWORD=%s|\n' "$pw"
   } | sed -f /dev/stdin .env.example > .env.part
   printf 'admin:%s\n' "$pw" > "$ROOT/runs/secrets/nasiko.auth"
   mv .env.part .env)   # last, so a first start cut short begins again
fi

# Bind every published port to this machine only.
private=false
[ "${LA_NASIKO_PRIVATE_MCP:-0}" = 1 ] && private=true
cat > docker-compose.override.yml <<YAML
services:
  postgres: { ports: !override ["127.0.0.1:5432:5432"] }
  redis: { ports: !override ["127.0.0.1:6379:6379"] }
  rustfs: { ports: !override ["127.0.0.1:9000:9000"] }
  otel-collector: { ports: !override ["127.0.0.1:4317:4317", "127.0.0.1:4318:4318"] }
  tempo: { ports: !override ["127.0.0.1:3200:3200"] }
  loki: { ports: !override ["127.0.0.1:3100:3100"] }
  server:
    ports: !override ["127.0.0.1:8080:8080"]
    # true only with LA_NASIKO_PRIVATE_MCP=1: the gateway may then reach Relate's read-only MCP server on this
    # machine (host.docker.internal:7688), a private address it refuses otherwise.
    # MCP_TOOL_SEARCH_MODE=none: the gateway lists a connector's real tools (prefixed), not only
    # its search meta-tools, so memory.py can check that Relate offers nothing but the two reads.
    environment: { MCP_ALLOW_PRIVATE_URLS: "$private", MCP_TOOL_SEARCH_MODE: "none" }
YAML
docker compose up -d --build
for _ in $(seq 1 120); do
  curl -fsS http://127.0.0.1:8080/health >/dev/null 2>&1 && { (cd "$ROOT" && .venv/bin/python -m lookagain.nasiko user); echo "Nasiko is up on http://localhost:8080; stop it with scripts/nasiko.sh stop"; exit 0; }
  sleep 2
done
echo "Nasiko did not answer on :8080 yet; see: docker compose -f $DIR/docker-compose.yml logs server" >&2
exit 1
