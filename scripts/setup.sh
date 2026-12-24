#!/usr/bin/env bash
# Goes through everything this repository can use, one step at a time. Each step looks first, does nothing when the
# thing is there, asks before it installs or writes, and looks again afterwards. Stop with Ctrl-C and start again
# whenever you like; it goes on where something is missing.
#   scripts/setup.sh
# Steps marked (optional) are only for some runs: the recorded runs need nothing but Python.
set -euo pipefail
cd "$(dirname "$0")/.."
[ -t 0 ] || { echo "setup asks questions, so it needs a terminal. scripts/stack.sh doctor only looks." >&2; exit 2; }
missing=()
step() { printf '\n== %s\n' "$1"; }
yes_to() { local a; read -r -p "$1 [y/N] " a; [[ "$a" == [yY]* ]]; }

# try NAME CHECK QUESTION INSTALL...: CHECK is a function; INSTALL runs only after a yes, and CHECK decides if it worked.
try() {
  local name="$1" check="$2" question="$3"; shift 3
  step "$name"
  if "$check"; then echo "there"; return 0; fi
  if yes_to "$question"; then "$@" || echo "that did not work (see above)"; fi
  if "$check"; then echo "done"; return 0; fi
  echo "still missing"; missing+=("$name"); return 1
}

find_python() { # the newest of the versions CrewAI supports
  local v
  for v in "${PYTHON:-}" python3.13 python3.12 python3.11; do
    [ -n "$v" ] && command -v "$v" >/dev/null && { echo "$v"; return; }
  done
  return 1
}
have_packages() { [ -x .venv/bin/python ] && .venv/bin/python -c "import crewai, dapr, neo4j, pytest, rulegate" 2>/dev/null; }
make_venv() {
  if command -v uv >/dev/null; then uv sync --locked; return; fi
  local py
  py="$(find_python)" || { echo "install Python 3.11, 3.12 or 3.13 first"; return 1; }
  "$py" -m venv .venv && .venv/bin/python -m pip install -q -r requirements.txt
}
have_relate() { .venv/bin/python scripts/pins.py check relate >/dev/null 2>&1; }
have_dapr() { .venv/bin/python scripts/pins.py check dapr >/dev/null 2>&1; }
have_redis() { command -v redis-server >/dev/null; }
get_redis() {
  if command -v brew >/dev/null; then brew install redis
  elif command -v apt-get >/dev/null; then sudo apt-get install -y redis-server
  else echo "install Redis with this system's package manager"; return 1; fi
}
have_env() { [ -f .env ] && [ -z "$(find -L .env -perm -004)" ] && [ -z "$(find -L .env -perm -040)" ]; }
make_env() { if [ ! -e .env ]; then (umask 077; cp .env.example .env); else chmod 600 .env; fi; }
have_model_key() { grep -qE '^(GEMINI_API_KEY|FAL_KEY|FAL_KEY_B64|ANTHROPIC_API_KEY)=.+' .env 2>/dev/null; }
put_model_key() {
  local name value
  read -r -p "Which one: GEMINI_API_KEY, FAL_KEY or ANTHROPIC_API_KEY? " name
  case "$name" in GEMINI_API_KEY|FAL_KEY|ANTHROPIC_API_KEY) ;; *) echo "no such setting"; return 1 ;; esac
  read -r -s -p "Paste it (it is not shown): " value; echo
  [ -n "$value" ] || return 1
  # through standard input, so that the key is in no command line
  printf '%s' "$value" | .venv/bin/python -c '
import sys
from pathlib import Path
name, value, env = sys.argv[1], sys.stdin.read().strip(), Path(".env")
lines = [x for x in env.read_text().splitlines() if not x.startswith(name + "=")]
env.write_text("\n".join([*lines, f"{name}={value}"]) + "\n")' "$name"
}
have_pages() { [ -d node_modules ]; }
have_diagrid() { command -v diagrid >/dev/null && diagrid project list >/dev/null 2>&1; }
sign_in_diagrid() {
  command -v diagrid >/dev/null || { echo "install the Diagrid CLI first: https://docs.diagrid.io/catalyst"; return 1; }
  diagrid login
}
hooks_on() { [ "$(git config core.hooksPath)" = hooks ]; }

try "Python packages" have_packages "Make .venv and install the pinned packages?" make_venv || {
  echo "Nothing else can be checked without them."; exit 1; }
echo "The recorded runs can be checked now: scripts/verify.sh"
try "Relate, the graph database (new runs)" have_relate "Download the pinned release into .tools/bin and check its hash?" .venv/bin/python scripts/pins.py install relate || true
try "Dapr, the workflow engine (new runs)" have_dapr "Download the pinned release into .tools/bin and check its hash?" .venv/bin/python scripts/pins.py install dapr || true
try "Redis (new runs)" have_redis "Install it with this system's package manager?" get_redis || true
try "The settings file .env, readable by you only (optional)" have_env "Make it from .env.example, or close it to others?" make_env || true
if have_env; then
  try "A model key (optional; without one a stand-in answers)" have_model_key "Put one in .env? Calls with it cost money." put_model_key || true
fi
try "The pages' checking tools (optional)" have_pages "Install them with npm ci?" npm ci || true
try "Diagrid Catalyst, the hosted workflow engine (optional)" have_diagrid "Sign in? It opens a browser." sign_in_diagrid || true
try "The Git hooks, which let only checked files be committed (optional)" hooks_on "Turn them on for this clone?" git config core.hooksPath hooks || true

echo
.venv/bin/python scripts/doctor.py || true
if [ "${#missing[@]}" -gt 0 ]; then printf 'Left out: %s\n' "${missing[@]}"; else echo "Nothing is missing."; fi
