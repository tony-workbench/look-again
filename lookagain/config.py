"""Settings. Everything comes from environment variables; no secrets in the repo."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUNS = Path(os.environ.get("LA_RUNS_DIR", ROOT / "runs"))
RUNS.mkdir(parents=True, exist_ok=True)

# Time scale: 10 means "everything that waits, waits 10x shorter" (rate-limit window,
# Retry-After, manager reminder and expiry timers, distributor 'processing' delay).
# The UI shows the scale whenever it is not 1.
TIME_SCALE = float(os.environ.get("LA_TIME_SCALE", "10"))

DIST_URL = os.environ.get("LA_DISTRIBUTOR_URL", "http://127.0.0.1:8701")
WEB_PORT = int(os.environ.get("LA_WEB_PORT", "8700"))

# Relate (relatedb.ai) serves the graph over Bolt; scripts/stack.sh starts it on :7687 with
# the credential in runs/relate.auth ("user:password", created on first start, mode 0600).
# NEO4J_URI / NEO4J_USERNAME / NEO4J_PASSWORD point the same code at any other Bolt server.
NEO4J_URI = os.environ.get("NEO4J_URI", "bolt://127.0.0.1:7687")
_AUTH_FILE = Path(os.environ.get("LA_RELATE_AUTH_FILE", ROOT / "runs" / "relate.auth"))
_file_user, _, _file_password = (_AUTH_FILE.read_text().strip() if _AUTH_FILE.exists() else "").partition(":")
if os.environ.get("NEO4J_USERNAME") or os.environ.get("NEO4J_PASSWORD"):   # both from the environment
    NEO4J_USER, NEO4J_PASSWORD = os.environ.get("NEO4J_USERNAME", ""), os.environ.get("NEO4J_PASSWORD", "")
else:                                                                     # or both from the file
    NEO4J_USER, NEO4J_PASSWORD = _file_user, _file_password
NEO4J_DATABASE = os.environ.get("NEO4J_DATABASE") or None
RELATE_HTTP = os.environ.get("LA_RELATE_HTTP", "http://127.0.0.1:7474")
RELATE_MCP = os.environ.get("LA_RELATE_MCP", "http://127.0.0.1:7688/mcp")

# Rules (see docs/how-it-works.md, "Decisions"): seconds before scaling.
RATE_LIMIT_PER_WINDOW = 120          # simulated supplier limit (our own demo choice)
RATE_WINDOW_S = 60.0
CLIENT_TIMEOUT_S = 3.0               # distributor call timeout
TIMEOUT_RETRIES = 3
UNAVAILABLE_RETRIES = 20   # 502/503/504 from the supplier: wait and try again, up to this many times
# The harness gives up on a run when no span or event was written for this long (it does not hang).
STALL_S = 300.0
MODEL_PARALLEL = 4   # model calls sent at once when matching lines (stays under provider rate limits)
PROCESSING_RECHECKS = 3              # 'processing' order lookups before giving up
PROCESSING_WAIT_S = 5.0
LATE_LANDING_RECHECKS = 3            # after a timeout or crash, look again 3x (1x, 2x, 4x the timeout) before resending
RESENDS_BEFORE_HOLD = 2              # after this many unanswered sends (each looked up first), the supplier breaker holds the run
REMIND_AFTER_S = 2 * 3600            # manager reminder
EXPIRE_AFTER_S = 8 * 3600            # line dropped if the manager never answers
DIRECTOR_LIMIT = 5000.0              # second approval level (our own demo choice; policy/purchasing.md rule 8)
LINE_DIRECTOR_LIMIT = 2000.0         # a line's answer costing more than this above its approval needs the director too
ESCALATE_AFTER_S = 4 * 3600          # an unanswered question goes to the approver's deputy
BIKES = 500                          # bikes in this build (our demo batch)
# Deliveries (simulated supplier): one supplier week lasts LA_WEEK_S seconds in a run, so a build
# that waits weeks for its parts is followed in a few minutes. Transit after shipping, per supplier.
WEEK_S = float(os.environ.get("LA_WEEK_S", "30"))   # long enough that a card written by the model lands inside one week
TRANSIT_WEEKS = {"dk": 1, "alt": 2}
SLIPS = {"2": 3, "44": 3}             # line: weeks its delivery slips, announced a week after the order
MAX_TRACK_WEEKS = 40                 # the build tracker stops looking after this many weeks


# Human waits (manager reminder / expiry) are hours; the demo shrinks them separately
# so that 2 hours become 20 seconds (LA_HUMAN_SCALE=360).
HUMAN_SCALE = float(os.environ.get("LA_HUMAN_SCALE", "360"))


def scaled(seconds: float) -> float:
    return seconds / TIME_SCALE


def human(seconds: float) -> float:
    return seconds / HUMAN_SCALE
