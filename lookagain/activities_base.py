"""What every activity needs: which run and instance it works for, the planned crash points, and one
way to ask the model so its call lands in the trace."""

from __future__ import annotations

import contextlib
import fcntl
import functools
import os
import signal
import time
from collections.abc import Callable, Iterator

from . import budget, config, model_routes, safety, trace
from .records import InstanceId, RunId
from .redact import redact


def ctxinfo(inp: dict) -> tuple[RunId, InstanceId]:
    """The run and the instance, once this instance may still act."""
    rdir, inst = config.RUNS / inp["run"], inp["instance"]
    # 'Restart from scratch' throws the old run away: the harness marks its instance
    # abandoned before the worker comes back, so leftover steps of it do nothing.
    if (rdir / f"abandoned-{inst}").exists():
        raise RuntimeError("instance abandoned by a restart from scratch")
    # Every worker under the app ID can be handed any open instance of that app. An instance
    # left open by an earlier, stopped attempt of the same run would otherwise act on this
    # attempt's PO, so only the instances (and their child workflows) this attempt started may act.
    live = [p.name[5:] for p in rdir.glob("live-*")]
    if not any(inst == x or inst.startswith(x + "-") for x in live):
        raise RuntimeError(f"instance {inst} is not part of the current attempt of {inp['run']}")
    return inp["run"], inst


def _die(inp: dict, point: str) -> None:
    run_id, inst = ctxinfo(inp)
    trace.emit(run_id, inst, "crash", point, status="killed")
    os.kill(os.getpid(), signal.SIGKILL)


def kill_point(inp: dict, point: str) -> None:
    """Hard crash (SIGKILL, no cleanup) at a planned point, once per run.
    In a baseline run the same point is a pause instead: the harness applies the
    same simulated world changes, then lets the run continue."""
    rdir = config.RUNS / inp["run"]
    armed = rdir / "kill-next-send"  # live demo: "pull the plug" button
    if point.startswith("after_send:") and armed.exists():
        armed.unlink(missing_ok=True)
        _die(inp, point)
    kills = point in inp.get("kills", [])
    marker = rdir / f"point-{point.replace(':', '-')}.done"
    if marker.exists() or not (kills or point in inp.get("pauses", [])):
        return
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(str(time.time()))
    if kills:
        _die(inp, point)
    run_id, inst = ctxinfo(inp)
    trace.emit(run_id, inst, "pause", point)
    while not (rdir / "resume.ok").exists():
        time.sleep(0.05)


@contextlib.contextmanager
def one_at_a_time(run: str, line: int, what: str) -> Iterator[None]:
    """Holds one line's order at a supplier, or its expedite, for one activity at a time on this machine: the
    engine can hand the same activity out again while a slow first one is still at work. The second then finds
    the first one's record instead of sending too. A worker that dies lets go of the file by itself."""
    folder = config.RUNS / "locks"
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / f"{run}-{line}-{what}", "w") as f:  # forget.py knows this name
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def ask_model(
    inp: dict, name: str, ask: Callable[[], tuple[dict, dict]], *, line: int | None = None, facts: dict | None = None
) -> tuple[dict, dict]:
    """One model task: the brakes first, then the call with this instance's trace named, then its record
    and one record per request under it. Returns the answer and its usage. When the account is empty or the
    subscription's limit is reached, Stop is pressed and the task is asked again after Resume."""
    run_id, inst = ctxinfo(inp)
    while True:
        answer, usage = _ask_once(inp, name, ask, line, facts)
        if not inp.get("guard") or usage.get("error_category") != "quota":
            return answer, usage
        if not safety.state():  # another task may have met the same limit
            safety.trip(run_id, inst, "model_quota", usage["error_fix"], line)


def _ask_once(
    inp: dict, name: str, ask: Callable[[], tuple[dict, dict]], line: int | None, facts: dict | None
) -> tuple[dict, dict]:
    run_id, inst = ctxinfo(inp)
    if inp.get("guard"):
        budget.before_model(run_id, inst, name)
    t = time.monotonic()
    # the other ways of the comparison do not look at Stop
    hold = functools.partial(safety.wait_while_stopped, run_id, inst, name) if inp.get("guard") else None
    with trace.for_instance(inst, inp.get("po")), model_routes.holding(hold):
        answer, usage = ask()
    ms = (time.monotonic() - t) * 1000
    budget.add((usage.get("input_tokens") or 0) + (usage.get("output_tokens") or 0))
    seen = {k: v for k, v in usage.items() if k != "requests"}
    if seen.get("rejected"):  # the refused text is kept short and with secrets masked
        seen["rejected"] = [{**r, "answer": redact(r.get("answer", ""))} for r in seen["rejected"]]
    task = trace.emit(run_id, inst, "model", name, line=line, ms=ms, **(facts or {}), **seen)
    for row in usage.get("requests") or []:
        ended = row["started"] + row["ms"] / 1000
        trace.emit(run_id, inst, "model_request", name, line=line, ended=ended, task=task["hash"][:16], **row)
    return answer, usage
