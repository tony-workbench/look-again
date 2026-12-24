"""Model tokens used by all runs together in one UTC day, and the brake on them.

safety.before_model stops one run that uses too much; many runs in a day would pass that. Every
model answer adds its tokens to runs/model-tokens/<day>.txt; at LA_MAX_TOKENS_PER_DAY Stop is pressed
before the next model call, and a person decides whether the runs go on.
"""

from __future__ import annotations

import os
from pathlib import Path

from . import config, safety, settings
from .log import utc_now

MAX_TOKENS_PER_DAY = settings.whole("LA_MAX_TOKENS_PER_DAY")
TOKENS_A_RUN = 50_000  # what a batch reckons per run: the 40 of recovery-1 took 43,000 each on average


def _today() -> Path:
    return config.RUNS / "model-tokens" / f"{utc_now()[:10]}.txt"


def add(tokens: int) -> None:
    """One line per answer, added in one write, so workers at the same time never lose each other's."""
    if tokens <= 0:
        return
    p = _today()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(p, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(fd, f"{tokens}\n".encode())
    finally:
        os.close(fd)


def used_today() -> int:
    p = _today()
    return sum(int(x) for x in p.read_text().split() if x.isdigit()) if p.exists() else 0


def no_room_for(runs: int) -> str:
    """Why today's tokens do not carry this many runs with a real model, or "" when they do. A batch asks
    this before its first run, so it is not stopped halfway."""
    need, left = runs * TOKENS_A_RUN, MAX_TOKENS_PER_DAY - used_today()
    if need <= left:
        return ""
    return (
        f"{runs} runs need about {need:,} model tokens and {max(left, 0):,} are left today (UTC): "
        "run it tomorrow, or raise LA_MAX_TOKENS_PER_DAY"
    )


def before_model(run_id: str, instance: str, what: str) -> None:
    """Every brake on a model call: Stop, this run's tokens, then the day's."""
    safety.before_model(run_id, instance, what)
    used = used_today()
    if used >= MAX_TOKENS_PER_DAY:
        why = f"{used:,} model tokens used today by all runs, the limit is {MAX_TOKENS_PER_DAY:,}"
        safety.trip(run_id, instance, "daily_tokens", why, tokens=used)
        safety.wait_while_stopped(run_id, instance, what)
