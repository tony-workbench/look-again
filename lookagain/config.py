"""The values the code uses. They come from the environment through settings.py; no secrets in the repo."""

from __future__ import annotations

from pathlib import Path

from . import settings

settings.check_all()

ROOT = Path(__file__).resolve().parent.parent
RUNS = Path(settings.find("LA_RUNS_DIR") or ROOT / "runs")
RUNS.mkdir(parents=True, exist_ok=True)

# Logins and tokens this repository generates live in one folder only this user can open.
SECRETS = Path(settings.find("LA_SECRETS_DIR") or ROOT / "runs" / "secrets")


def secret_file(name: str) -> Path:
    """Where a generated secret is kept. A file left in runs/ by an earlier version is moved in."""
    SECRETS.mkdir(parents=True, exist_ok=True, mode=0o700)
    SECRETS.chmod(0o700)
    kept, old = SECRETS / name, ROOT / "runs" / name
    if not settings.find("LA_SECRETS_DIR") and old.exists() and not kept.exists():
        old.replace(kept)
        kept.chmod(0o600)
    return kept


# Time scale: 10 means "everything that waits, waits 10x shorter" (rate-limit window,
# Retry-After, manager reminder and expiry timers, distributor 'processing' delay).
# The UI shows the scale whenever it is not 1.
TIME_SCALE = settings.number("LA_TIME_SCALE")

DIST_URL = settings.text("LA_DISTRIBUTOR_URL")
WEB_PORT = settings.whole("LA_WEB_PORT")

# Relate (relatedb.ai) serves the graph over Bolt; scripts/stack.sh starts it on :7687 with
# the credential in runs/secrets/relate.auth ("user:password", created on first start, mode 0600).
# NEO4J_URI / NEO4J_USERNAME / NEO4J_PASSWORD point the same code at any other Bolt server.
NEO4J_URI = settings.text("NEO4J_URI")
_AUTH_FILE = Path(settings.find("LA_RELATE_AUTH_FILE") or secret_file("relate.auth"))
_file_user, _, _file_password = (_AUTH_FILE.read_text().strip() if _AUTH_FILE.exists() else "").partition(":")
if settings.find("NEO4J_USERNAME") or settings.find("NEO4J_PASSWORD"):  # both from the environment
    NEO4J_USER, NEO4J_PASSWORD = settings.text("NEO4J_USERNAME"), settings.text("NEO4J_PASSWORD")
else:  # or both from the file
    NEO4J_USER, NEO4J_PASSWORD = _file_user, _file_password
# The read-only MCP server has its own login, in a file beside the writer's (scripts/stack.sh writes both).
_READ_FILE = _AUTH_FILE.with_name("relate-read.auth")
if _READ_FILE.exists() and not (settings.find("NEO4J_USERNAME") or settings.find("NEO4J_PASSWORD")):
    RELATE_READ_USER, _, RELATE_READ_PASSWORD = _READ_FILE.read_text().strip().partition(":")
else:
    RELATE_READ_USER, RELATE_READ_PASSWORD = NEO4J_USER, NEO4J_PASSWORD
NEO4J_DATABASE = settings.find("NEO4J_DATABASE")
RELATE_MCP = settings.text("LA_RELATE_MCP")

# Rules (see docs/how-it-works.md, "Decisions"): seconds before scaling.
RATE_LIMIT_PER_WINDOW = 120  # simulated supplier limit (our own demo choice)
RATE_WINDOW_S = 60.0
CLIENT_TIMEOUT_S = 3.0  # distributor call timeout
SUPPLIER_CALL_LIMIT_S = 600.0  # one supplier call with all its retries and waits ends after this long
SUPPLIER_CALL_LEAST_S = 5.0  # but never sooner than this, however short the scaled waits are
SLOW_CALL_S = 2.0  # a supplier answer slower than this (scaled) is written to the log
SLOW_CALL_LEAST_S = 0.25  # and never for less: a real network does not run faster in a scaled run
TIMEOUT_RETRIES = 3
UNAVAILABLE_RETRIES = 20  # 502/503/504 from the supplier: wait and try again, up to this many times
# The harness gives up on a run when no span or event was written for this long (it does not hang).
STALL_S = 300.0
MODEL_PARALLEL = 4  # model calls sent at once when matching lines (stays under provider rate limits)
PROCESSING_RECHECKS = 3  # 'processing' order lookups before giving up
PROCESSING_WAIT_S = 5.0
LATE_LANDING_RECHECKS = 3  # after a timeout or crash, look again 3x (1x, 2x, 4x the timeout) before resending
RESENDS_BEFORE_HOLD = 2  # after this many unanswered sends (each looked up first), the supplier breaker holds the run
REMIND_AFTER_S = 2 * 3600  # manager reminder
EXPIRE_AFTER_S = 8 * 3600  # line dropped if the manager never answers
DIRECTOR_LIMIT = 5000.0  # second approval level (our own demo choice; policy/purchasing.md rule 8)
LINE_DIRECTOR_LIMIT = 2000.0  # a line's answer costing more than this above its approval needs the director too
ESCALATE_AFTER_S = 4 * 3600  # an unanswered question goes to the approver's deputy
BIKES = 500  # bikes in this build (our demo batch)
# Deliveries (simulated supplier): one supplier week lasts LA_WEEK_S seconds in a run, so a build
# that waits weeks for its parts is followed in a few minutes. Transit after shipping, per supplier.
WEEK_S = settings.number("LA_WEEK_S")  # long enough that a card written by the model lands inside one week
TRANSIT_WEEKS = {"dk": 1, "alt": 2}
SLIPS = {"2": 3, "44": 3}  # line: weeks its delivery slips, announced a week after the order
MAX_TRACK_WEEKS = 40  # the build tracker stops looking after this many weeks


# Human waits (manager reminder / expiry) are hours; the demo shrinks them separately
# so that 2 hours become 20 seconds (LA_HUMAN_SCALE=360).
HUMAN_SCALE = settings.number("LA_HUMAN_SCALE")


def scaled(seconds: float) -> float:
    return seconds / TIME_SCALE


def human(seconds: float) -> float:
    return seconds / HUMAN_SCALE
