"""How much of a run's time is left, so no outside call is started that would outlive the run.

The harness marks each attempt with a file runs/<run>/live-<instance> and gives the run up after
LA_RUN_TIMEOUT_S, plus the time it was held by Stop (at most LA_HELD_LIMIT_S). A run with no such
file (a test, an exam) has no limit.
"""

from __future__ import annotations

import time

from . import config, settings

RUN_LIMIT_S = settings.number("LA_RUN_TIMEOUT_S") + settings.number("LA_HELD_LIMIT_S")


class RunOver(RuntimeError):
    """The run's time is used up: nothing more is started for it."""


def left_s(run_id: str) -> float | None:
    """Seconds until the harness has certainly given the run up; None when it has no limit."""
    started = [f.stat().st_mtime for f in (config.RUNS / run_id).glob("live-*")]
    return max(started) + RUN_LIMIT_S - time.time() if started else None


def clamp(run_id: str, seconds: float) -> float:
    """`seconds`, cut to what the run has left."""
    left = left_s(run_id)
    if left is None:
        return seconds
    if left <= 0:
        raise RunOver(f"run {run_id} is past its time limit")
    return min(seconds, left)
