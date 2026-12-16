#!/usr/bin/env bash
# Clone this repository into a temporary folder and run every README command that needs
# no account and no running services: install, tests, the replay check and the static demo.
#   scripts/fresh_clone_check.sh            # clones the current checkout's HEAD
set -euo pipefail
src="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d)"
trap '{ [ -n "${srv:-}" ] && kill "$srv" && wait "$srv"; } 2>/dev/null || true; rm -rf "$tmp"' EXIT

git clone -q "$src" "$tmp/look-again"
cd "$tmp/look-again"
# CrewAI supports Python 3.10 to 3.13: use the newest of those found (or $PYTHON)
py="${PYTHON:-}"
for v in python3.13 python3.12 python3.11; do [ -n "$py" ] && break; command -v "$v" >/dev/null && py="$v"; done
[ -n "$py" ] || { echo "needs Python 3.11 to 3.13"; exit 1; }
"$py" -m venv .venv
# shellcheck source=/dev/null
. .venv/bin/activate
pip install -q -r requirements.txt

python -m pytest -q tests -p no:cacheprovider
for r in s0-look_again s0-l9; do python -m lookagain.replay "$r" >/dev/null || { echo "replay check failed: $r"; exit 1; }; done
python -m lookagain.attacks >/dev/null || { echo "a try to cheat the gate got through"; exit 1; }
python -m lookagain.stops >/dev/null || { echo "something went out while Stop was on"; exit 1; }

port=8765
python -m http.server -d demo "$port" >/dev/null 2>&1 &
srv=$!
for _ in $(seq 50); do curl -fs "http://127.0.0.1:$port/" >/dev/null && break; sleep 0.1; done
for f in index.html try.js try.css walkthrough.html live.html watch.html recovery.js recovery.css recovery.vtt data/recovery.json data/approvals.json data/flow.json app.js style.css data/replay.json data/scoreboard.json data/story.json data/why__131.json data/gate.json img/parts/parts.json img/parts/bike.webp; do
  curl -fs -o /dev/null "http://127.0.0.1:$port/$f" || { echo "demo file missing: $f"; exit 1; }
done

# Nothing in the tree points at one machine.
if git grep -nE '/Users/|/home/[a-z]' -- . ':!scripts/fresh_clone_check.sh' ':!tests/test_no_secrets_in_tree.py'; then
  echo "absolute local path found"; exit 1
fi
echo "fresh clone: install, tests, replay check and demo OK"
