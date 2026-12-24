#!/usr/bin/env bash
# Clone this repository into a temporary folder and run every README command that needs no account and no running
# service: install, scripts/verify.sh, and the static demo, drawn in a headless browser when one is there.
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
pip install -q --require-hashes -r requirements-dev.txt
if command -v npm >/dev/null; then npm ci --silent --no-fund --no-audit; fi

# With npm and a browser this also draws the demo and the console and fails on any page error.
scripts/verify.sh

# The demo as the README serves it, on a port the system picks.
python -u -m http.server -b 127.0.0.1 -d demo 0 >"$tmp/served" 2>/dev/null &
srv=$!
port=""
for _ in $(seq 100); do
  port="$(sed -n 's/.* port \([0-9]*\).*/\1/p' "$tmp/served")"
  [ -n "$port" ] && break
  sleep 0.1
done
[ -n "$port" ] || { echo "could not serve the demo"; exit 1; }
git ls-files demo | sed 's|^demo/||' | while read -r f; do
  curl -fs -o /dev/null "http://127.0.0.1:$port/$f" || { echo "demo file not served: $f"; exit 1; }
done
python - "$port" <<'PY'
"""Every file a demo page names is in the repository."""
import re
import sys
import urllib.request
from pathlib import Path
from urllib.parse import urljoin

base = f"http://127.0.0.1:{sys.argv[1]}/"
wrong = []
for page in sorted(Path("demo").glob("*.html")):
    for link in re.findall(r'(?:src|href)="([^"#]+)"', page.read_text()):
        url = urljoin(base + page.name, link)
        if url.startswith(base):
            try:
                urllib.request.urlopen(url, timeout=10).close()
            except OSError as e:
                wrong.append(f"{page.name}: {link}: {e}")
print("\n".join(wrong) or "every file the demo pages name is there")
sys.exit(bool(wrong))
PY
echo "fresh clone: install, checks and demo OK"
