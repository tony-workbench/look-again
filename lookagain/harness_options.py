"""How a run is asked for, and the fingerprint that says which code and options a recorded run depends on."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, fields

from . import config, settings

RUN_TIMEOUT_S = settings.number("LA_RUN_TIMEOUT_S")


@dataclass
class Options:
    """What can be asked of one run (harness.run_one takes them by name).

    `live` carries the run's events and boots for the page to follow. By default the presenter pulls the
    plug; explicit `kills` also work in live mode. `kills` replaces the planned kill point with any list of
    points (read:L, before_send:L, after_send:L; each fires once, so two points mean two crashes)."""

    crash: bool = True
    manager_delay: float = 1.0
    timeout: float = RUN_TIMEOUT_S
    kill_during_ask: int | None = None  # kill the worker while this line's question waits on the manager
    hang: list[str] | None = (
        None  # order:150 hangs past the timeout, order:150*3 three times, lose:order:140 never lands
    )
    decision_delay: float | None = None
    live: dict | None = None
    kills: list[str] | None = None
    kill_on_restart: bool = False  # kill the new worker again just after it comes up
    supplier_down_s: float = 0  # the supplier answers 503 this long from the first crash
    guard: bool = True
    phone: bool = False  # a person answers the changed-line questions on the phone inbox
    resume: bool = False  # keep a run that finished before with the same code, model and options
    upgrade: bool = False  # start on the workflow code from before the retry policy, restart on the current code
    # Stop pressed during the run: {"at": "restart" | "ask:<line>" | "breaker", "hold_s": seconds before Resume,
    # "kill": kill and restart the worker while it is stopped}; "breaker" waits for a breaker to trip by itself
    stop: dict | None = None
    worker_env: dict | None = None  # added to every worker's environment
    down_s: float = 0  # the worker stays down this long after the first crash
    expire_while_down: bool = False  # every approval of the PO is made to run out while the worker is down
    ack_up: dict | None = None  # {line: percent}: the supplier confirms those lines above the ordered price, in a note
    silent: list[str] | None = None  # questions the first approver never answers, so a deputy does
    slips: dict | None = None  # deliveries that slip
    expire_by_clock: bool = False  # the worker stays down until the approvals run out by themselves

    def asked(self, mode: str, run: str) -> dict:
        """The run as asked for. Options added later are left out while unused, so a run recorded before
        they existed still counts as asked for in the same way."""
        out = {f.name: getattr(self, f.name) for f in fields(self) if f.name not in NOT_PART_OF_THE_RUN}
        if not self.expire_by_clock:
            del out["expire_by_clock"]
        return {"mode": mode, "run": run, **out}

    def all_default(self) -> bool:
        skip = {*NOT_PART_OF_THE_RUN, "crash"}
        return all(getattr(self, f.name) == f.default for f in fields(self) if f.name not in skip)


NOT_PART_OF_THE_RUN = ("live", "resume", "timeout")


def fingerprint(options: dict, code: bool = True) -> str:
    """What a recorded run depends on: the code, the model and how the run was asked for. A run
    with the same fingerprint that finished is kept by --resume instead of being run again.
    code=False leaves the code out: the run as asked for, whatever code ran it."""
    h = hashlib.sha256()
    if code:
        for f in sorted((config.ROOT / "lookagain").glob("*.py")):
            h.update(f.name.encode() + f.read_bytes())
    model: dict[str, object] = {"model": settings.find("LA_MODEL"), "via": settings.find("LA_MODEL_VIA")}
    if jobs := {name: said for name in settings.MODEL_JOBS if (said := settings.find(name))}:
        model["jobs"] = jobs  # left out while unused, so a run recorded before this was read still counts
    model["options"] = options
    h.update(json.dumps(model, sort_keys=True, default=str).encode())
    return h.hexdigest()[:16]


def kept(run: str, mode: str, opt: Options) -> dict | None:
    """The run's saved result when --resume may keep it instead of running it again, else None. Says so."""
    old = find_kept(run, mode, opt)
    if old:
        same = "model and options on earlier code" if old.get("kept_from_earlier_code") else "code, model and options"
        print(f"{run}: kept, finished before with the same {same}", flush=True)
    return old


def find_kept(run: str, mode: str, opt: Options) -> dict | None:
    old = config.RUNS / run / "result.json"
    if not opt.resume or opt.live is not None or not old.exists():
        return None
    prev = json.loads(old.read_text())
    if prev.get("status") != "COMPLETED":
        return None
    asked = opt.asked(mode, run)
    if prev.get("fingerprint") == fingerprint(asked):
        return prev
    # LA_KEEP_FINISHED=1: a long batch cut by a fix goes on from where it was cut. A run that finished with
    # the same model and options is kept, and says it ran on earlier code. A result from before options were
    # recorded is kept only if this run is asked with every default option and the result is newer than
    # LA_KEEP_SINCE (an epoch second).
    before_options = (
        prev.get("options_fp") is None
        and opt.all_default()
        and old.stat().st_mtime > settings.number("LA_KEEP_SINCE")
        and prev.get("mode") == mode
        and prev.get("crash") == opt.crash
    )
    same = prev.get("options_fp") == fingerprint(asked, code=False) or before_options
    clean = not prev.get("foreign_workers") and not prev.get("stale_instances")
    if settings.find("LA_KEEP_FINISHED") == "1" and same and clean:
        return {**prev, "kept_from_earlier_code": True}
    return None
