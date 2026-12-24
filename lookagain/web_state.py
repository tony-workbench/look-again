"""What the console's routes share: the live run it follows, the recorded results, and the sentences
for a service that does not answer.

The name of the live run is kept in runs/console.json, so a console started again still shows the run
and its open questions. The run's thread lives in one console process: start one console at a time.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TypedDict

import grpc
from neo4j.exceptions import DriverError, Neo4jError

from . import config, run_name
from .log import error_code, log, utc_now
from .safety import write_whole
from .schemas import ApiError

KEEP_OPERATIONS = 50
WHOLE_RUN = {"run", "mode", "crash", "status", "seconds", "events", "orders", "manager", "po"}


class Live(TypedDict):
    thread: threading.Thread | None
    run: str | None
    error: str | None
    h: dict  # filled by the harness: events, boots, t0, worker


# shortcut: the running thread is known only to this process; a second console sees the run's name and
# its questions, but cannot pull its plug.
LIVE: Live = {"thread": None, "run": None, "error": None, "h": {}}
LOCK = threading.Lock()
GRAPH_ERRORS = (DriverError, Neo4jError, OSError)


def _file() -> Path:
    return config.RUNS / "console.json"


def _kept() -> dict:
    try:
        d = json.loads(_file().read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        log("console_state_unreadable", "warning", code=error_code(e))
        return {}
    return d if isinstance(d, dict) else {}


def _is_run(name: str) -> bool:
    try:
        return bool(run_name.checked(name))
    except run_name.BadRunName:
        return False


def current_run() -> str | None:
    """The live run: this process's, else the one an earlier console started."""
    if LIVE["run"]:
        return LIVE["run"]
    run = _kept().get("run")
    if isinstance(run, str) and _is_run(run) and (config.RUNS / run).is_dir():
        return run
    return None


def remember(run: str, operation_id: str | None) -> None:
    ops = _kept().get("operations") or {}
    if operation_id:
        ops = dict(list({**ops, operation_id: run}.items())[-KEEP_OPERATIONS:])
    write_whole(_file(), json.dumps({"run": run, "started": utc_now(), "operations": ops}, indent=1))


def run_of_operation(operation_id: str | None) -> str | None:
    return (_kept().get("operations") or {}).get(operation_id) if operation_id else None


def result(run: str) -> dict:
    p = config.RUNS / run / "result.json"
    if not _is_run(run) or not p.exists():
        raise ApiError(404, "NO_SUCH_RUN", "no run with that name")
    r = json.loads(p.read_text())
    if missing := WHOLE_RUN - r.keys():  # e.g. a folder that only shows one part working
        raise ApiError(404, "NOT_A_WHOLE_RUN", f"this result has no {', '.join(sorted(missing))}: not a whole run")
    return r


def scoreboard() -> dict:
    p = config.RUNS / "scoreboard.json"
    if not p.exists():
        raise ApiError(
            404,
            "NO_SCOREBOARD",
            "no scoreboard yet: run python -m lookagain.harness --all && python -m lookagain.score",
        )
    return json.loads(p.read_text())


@contextmanager
def relate() -> Iterator[None]:
    """A read of the graph: when Relate is off or refuses the login, 503 and what to start."""
    try:
        yield
    except GRAPH_ERRORS as e:
        log("relate_failed", "error", code=error_code(e))
        raise ApiError(
            503, "RELATE_OFFLINE", "Relate is not answering. Start it with scripts/stack.sh up, then try again."
        ) from e


@contextmanager
def engine() -> Iterator[None]:
    """A call to the workflow engine: when it cannot be reached, nothing was delivered."""
    try:
        yield
    except (grpc.RpcError, OSError) as e:
        log("engine_failed", "error", code=error_code(e))
        raise ApiError(
            503,
            "ENGINE_OFFLINE",
            "The run is restarting, so your answer could not be delivered yet. "
            "The ask is still open; send it again in a moment.",
        ) from e


_refusals = threading.Lock()
MAX_REFUSALS = 1_000_000  # bytes; an older file is kept once, beside it


def keep_refusal(row: dict[str, object]) -> None:
    """One line per refused request in runs/console-refused.jsonl (never the key that was sent)."""
    p = config.RUNS / "console-refused.jsonl"
    with _refusals:
        try:
            if p.exists() and p.stat().st_size > MAX_REFUSALS:
                p.replace(p.with_suffix(".old.jsonl"))
            with open(p, "a") as f:
                f.write(json.dumps({"time": utc_now(), "event": "console_refused", **row}) + "\n")
        except OSError as e:  # a full disk does not open the console
            log("refusal_not_kept", "error", code=error_code(e))
