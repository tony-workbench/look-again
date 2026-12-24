"""What a supplier's status says about a part, read once: a plain code by code, any other text by the model.

One order asks once for one part and text. The reading is kept in the run's folder, so a second look at the line, and
a worker that starts again, find it there. A reading that failed is not kept: the next look asks again.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
from collections.abc import Mapping
from pathlib import Path

from . import activities_base as base
from . import config, lifecycle, model, prompts, safety, trace

FOLDER = "statuses"


def with_life(inp: dict, line: int, part: str, offer: Mapping) -> dict:
    """The offer with `life` beside the supplier's own words: the value, the last order date, and who read it."""
    return {**offer, "life": _read(inp, line, part, str(offer.get("status") or ""))}


def _read(inp: dict, line: int, part: str, text: str) -> dict:
    if known := lifecycle.coded(text):
        return {**known._asdict(), "by": "code"}
    asked = json.dumps([part, lifecycle.plain(text), prompts.prompt_hash("read_status"), model.models()["read_status"]])
    folder = config.RUNS / inp["run"] / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    f = folder / f"{hashlib.sha256(asked.encode()).hexdigest()[:24]}.json"
    with open(f.with_suffix(".lock"), "w") as lock:  # two looks at once: the second finds what the first one read
        fcntl.flock(lock, fcntl.LOCK_EX)  # a worker that dies lets go of it
        if (known := _kept(f)) is not None:
            return known
        got, usage = base.ask_model(inp, "read_status", lambda: model.read_status(text), line=line)
        life = {**got, "by": "model" if usage.get("fallback") is False else "nobody"}
        run_id, inst = base.ctxinfo(inp)
        trace.emit(run_id, inst, "step", "read_status", line=line, **life)
        if life["by"] == "model":
            safety.write_whole(f, json.dumps(life))
    return life


def _kept(f: Path) -> dict | None:
    """The reading in a file, or None when there is none that can be used: then the text is read again."""
    try:
        life = json.loads(f.read_text())
    except (OSError, ValueError):
        return None
    return life if lifecycle.kept(life) else None
