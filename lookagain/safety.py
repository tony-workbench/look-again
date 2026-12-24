"""The kill switch and the breakers that run before every order. Whether an approval covers an
order is Rulegate's answer (lookagain/rules.py); a 'block' trips outside_approval here.

One switch (JSON: source, reason, at, run). On Diagrid Catalyst it is a key in the project's
Diagrid key-value store (`kvstore`, Dapr's state API), read by every worker once a second, so a
Stop pressed on one machine holds the workers on every other; the file runs/STOP mirrors it on
each machine, and on a local sidecar the file alone is the switch. While it is on every order
and every model call waits where it is; the run is not lost, it carries on after Resume.
Anything can set it:
  the Stop button (live run page, phone inbox)               POST /api/stop
  the command line                                             python -m lookagain.safety stop
  the file itself                                              touch runs/STOP
  a breaker, below, which also writes a stop report            runs/<run>/stop-<time>-<breaker>.json
The switch also pauses the run's Dapr workflow instances (the purchase run and every line
waiting on the manager) with Dapr's own pause, so Diagrid shows them SUSPENDED and starts no
further step until Resume resumes them. The file still holds a step that was already running.

Resume is always explicit (python -m lookagain.safety resume, or Resume on a page). After a
breaker, Resume lets the held order go, except one outside every approval, which is never sent;
a breaker whose cause is still there trips again on the next order.

Breakers (checked in the runs that use Look Again's checks, before the call that would cross them):
  outside_approval  Rulegate blocked an order as outside its approval: another supplier, more
                    pieces or a higher price than approved, or a line whose approval says skip
  spend             money ordered on the PO would pass the money approved for it
  order_rate        more than MAX_ORDERS_PER_MINUTE orders sent in any 60 s
  supplier_errors   MAX_SUPPLIER_ERRORS supplier calls in a row failed after their retries
  tokens            the run's model tokens would pass MAX_TOKENS_PER_RUN

On Catalyst, while the switch in Diagrid's key-value store cannot be read (no good read for
STOP_STALE_S), orders and expedites wait too: another machine may have pressed Stop.

Approvals are scoped and expire: each line's newest receipt says which supplier, how many
pieces and at most what unit price (rules.limits_for), and until when (GRANT_TTL_S after the
approval). An expired approval is not refused outright: Rulegate sends the line back to the manager.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TypeVar

from . import config, run_name, settings, trace
from .log import error_code, log
from .rules import APPROVAL_TTL_S

STOP = config.RUNS / "STOP"
MAX_ORDERS_PER_MINUTE = settings.whole(
    "LA_MAX_ORDERS_PER_MINUTE"
)  # the busiest minute of the committed Look Again runs has 76
MAX_SUPPLIER_ERRORS = settings.whole("LA_MAX_SUPPLIER_ERRORS")
MAX_TOKENS_PER_RUN = settings.whole(
    "LA_MAX_TOKENS_PER_RUN"
)  # the run's token budget; a run where many lines go to the manager uses over 100,000
GRANT_TTL_S = (
    settings.number("LA_GRANT_TTL_S") if settings.find("LA_GRANT_TTL_S") else APPROVAL_TTL_S
)  # policy/purchasing.json limits (scaled like the manager's timers)

_lock = threading.Lock()
_sends: dict[str, deque] = defaultdict(deque)
_errors = {"n": 0}


_said: set[tuple[str, str]] = set()


def _say_once(event: str, code: str) -> None:
    """The switch is read several times a second, so the same trouble is logged once."""
    if (event, code) not in _said:
        _said.add((event, code))
        log(event, "warning", code=code)


def write_whole(path: Path, text: str) -> None:
    """Write beside the file, then rename: a process killed halfway never leaves half a file."""
    part = path.with_name(f"{path.name}.{os.getpid()}-{threading.get_ident()}.part")
    part.write_text(text)
    part.replace(path)


def write_result(path: Path, text: str, whole: bool) -> Path:
    """A results file that is kept in Git is only replaced by a whole result; one that was cut, blocked or made
    of some of its cases goes to <name>.partial.json beside it, which Git leaves out. Returns where it went."""
    part = path.with_suffix(".partial.json")
    out = path if whole else part
    write_whole(out, text)
    if whole:
        part.unlink(missing_ok=True)
    return out


STORE = settings.text("LA_STATE_STORE")  # Diagrid's managed key-value store
KEY = "look-again-stop"
T = TypeVar("T")
_kv = {
    "state": None,
    "started": False,
    "ok": None,
    "epoch": 0,
    "read_at": 0.0,
}  # epoch: bumped by every write from here
STOP_STALE_S = settings.number("LA_STOP_STALE_S")  # no good read of the shared switch for this long: hold


def _on_catalyst() -> bool:
    from . import target

    return bool(target.endpoint())


def _kv_write(s: dict | None) -> bool:
    if not _on_catalyst():
        return False
    _kv["epoch"] += 1
    try:
        from dapr.clients import DaprClient

        with DaprClient() as c:
            if s is None:
                c.delete_state(STORE, KEY)
            else:
                c.save_state(STORE, KEY, json.dumps(s))
        _kv["state"] = s
        _kv["epoch"] += 1
        return True
    except Exception as e:  # noqa: BLE001  the store is out of reach: the file switch still holds this machine
        from . import outbox

        if outbox.refused_for_quota(e):  # kept in Dapr's state format, written when the plan allows
            outbox.state(STORE, KEY, None if s is None else json.dumps(s))
        print(
            f"Diagrid key-value store not reachable ({type(e).__name__}); the file switch holds this machine",
            file=sys.stderr,
        )
        return False


def _kv_poll() -> None:
    """Every second: read the switch from Diagrid's key-value store and mirror it into runs/STOP."""
    from dapr.clients import DaprClient

    while True:
        try:
            with DaprClient() as c:
                while True:
                    ep = _kv["epoch"]
                    raw = c.get_state(STORE, KEY).data
                    if ep != _kv["epoch"]:  # a Stop or Resume from here landed meanwhile: read again
                        continue
                    new = json.loads(raw) if raw else None
                    if isinstance(new, str):  # written through the HTTP state API: encoded once more
                        new = json.loads(new)
                    new = new if isinstance(new, dict) else None
                    old, _kv["state"], _kv["ok"], _kv["read_at"] = _kv["state"], new, True, time.time()
                    if new and not old and not STOP.exists():
                        write_whole(STOP, json.dumps(new))  # pressed elsewhere
                    elif old and not new and STOP.exists():
                        try:
                            if json.loads(STOP.read_text()).get("at") == old.get("at"):
                                STOP.unlink(missing_ok=True)  # resumed elsewhere; a file made here by hand stays
                        except (ValueError, OSError) as e:  # the file stays: it holds this machine until Resume
                            log("stop_file_unreadable", "warning", code=error_code(e))
                    if old and not new:  # resumed elsewhere: the instances this machine paused are resumed here
                        for f in sorted(config.RUNS.glob("*/paused.json")):
                            threading.Thread(target=resume_instances, args=(f.parent.name,), daemon=True).start()
                    time.sleep(1)
        except Exception as e:  # noqa: BLE001
            from . import outbox

            _kv["ok"] = False
            _say_once("shared_stop_not_read", error_code(e))
            # refused for the plan's quota: each read would only spend more of it; look again in a minute
            time.sleep(60 if outbox.refused_for_quota(e) else 2)


def _watch() -> None:
    if not _kv["started"] and _on_catalyst():
        _kv["started"] = True
        threading.Thread(target=_kv_poll, daemon=True).start()


def state() -> dict | None:
    _watch()
    if not STOP.exists():
        return _kv["state"]
    try:
        s = json.loads(STOP.read_text())
        if isinstance(s, dict) and s.get("source"):
            return s
    except (ValueError, OSError) as e:  # not a switch this code wrote: it still means Stop
        _say_once("stop_file_unreadable", error_code(e))
    return {"source": "file", "reason": "runs/STOP exists"}  # made by hand (touch runs/STOP)


def unsynced() -> dict | None:
    """On Catalyst: the shared switch has not been read for STOP_STALE_S, so this machine cannot
    know whether Stop was pressed elsewhere. None when it is in sync (or there is no shared switch)."""
    if not _on_catalyst() or STOP_STALE_S <= 0:  # LA_STOP_STALE_S=0: the file switch alone, as on a local sidecar
        return None
    _watch()
    age = time.time() - _kv["read_at"]
    if _kv["ok"] and age <= STOP_STALE_S:
        return None
    return {
        "source": "stop_sync",
        "reason": "the Stop switch on Diagrid Catalyst could not be read"
        + (f" for {age:.0f} s" if _kv["read_at"] else " yet"),
    }


def stop(source: str, reason: str, run: str | None = None) -> dict:
    s = {"source": source, "reason": reason, "at": time.time(), "run": run}
    write_whole(STOP, json.dumps(s))
    _kv_write(s)
    # not daemon threads: a command-line Stop finishes pausing before it exits. With no run named,
    # every run that has an instance going is paused.
    for r in [run] if run else _safe(running_runs, []):
        threading.Thread(target=pause_instances, args=(r,)).start()
    return s


def _safe(f: Callable[[], T], default: T) -> T:
    try:
        return f()
    except Exception as e:  # noqa: BLE001  the engine is not reachable: the file switch alone holds the runs
        print(
            f"workflow engine not reachable ({type(e).__name__}); the file switch alone holds the runs", file=sys.stderr
        )
        return default


def resume() -> bool:
    """Turn the switch off and resume every run's paused instances (each run that has a
    paused.json, and any instance of those runs still SUSPENDED)."""
    _watch()
    had = STOP.exists() or bool(_kv["state"])
    STOP.unlink(missing_ok=True)
    _kv_write(None)
    _kv["state"] = None  # pressed here: off here, even if the shared store refused the write
    for f in sorted(config.RUNS.glob("*/paused.json")):
        resume_instances(f.parent.name)
    return had


_pause_lock = threading.Lock()


def run_of(instance: str) -> str | None:
    """The run an instance id belongs to: <run>-<HHMMSS>, then -L<n>, -U<n> or -a<n> for a child, or
    -ctb (the delivery tracker) and -ctb-R<n> (one late part); -again for a run started again on the
    same history."""
    m = re.fullmatch(r"(.+)-\d{6}(?:-again)?(?:-[LUa]\d+|-ctb(?:-R\d+)?)*", instance)
    return m.group(1) if m else None


def _all_ids() -> list[str]:
    from . import target

    c, ids, token = target.client(), [], None
    while True:
        page = c.list_workflow_instance_ids(page_size=200, continuation_token=token)
        ids += list(page.instance_ids)
        token = page.continuation_token
        if not token:
            return ids


def running_runs() -> list[str]:
    """Every run with an instance running or pending (what a Stop with no run named pauses)."""
    from . import target

    c = target.client()
    out = set()
    for i in _all_ids():
        st = c.get_workflow_state(i, fetch_payloads=False)
        if st and st.runtime_status.name in ("RUNNING", "PENDING") and run_of(i):
            out.add(run_of(i))
    return sorted(out)


def _instances(run: str, statuses: tuple = ("RUNNING", "PENDING")) -> list[str]:
    """The run's workflow instances in one of `statuses`: the purchase run and its ask_line children
    (not those of another run whose name starts the same)."""
    from . import target

    c, ids, token = target.client(), [], None
    while True:
        page = c.list_workflow_instance_ids(page_size=200, continuation_token=token)
        ids += [i for i in page.instance_ids if run_of(i) == run]
        token = page.continuation_token
        if not token:
            break
    out = []
    for i in ids:
        st = c.get_workflow_state(i, fetch_payloads=False)
        if st and st.runtime_status.name in statuses:
            out.append(i)
    return out


def _paused_file(run: str) -> Path:
    (config.RUNS / run).mkdir(parents=True, exist_ok=True)
    return config.RUNS / run / "paused.json"


def _owner(ids: Iterable[str]) -> str:
    """The run's own instance, so a Stop or Resume lands in the run's trace (and in Nasiko's copy
    of it) like every other record of the run; "-" when the run has no instance yet."""
    return trace.run_instance(sorted(ids)[0]) if ids else "-"


def pause_instances(run: str) -> list[str]:
    """Dapr pause on each running instance of the run. The ids go into runs/<run>/paused.json
    before they are paused (added to any already there), so a Resume never misses one; if the
    switch was turned off meanwhile, they are resumed at once. Best effort: when the engine
    cannot be reached the file switch alone holds the run."""
    from . import target

    with _pause_lock:
        try:
            ids = _instances(run)
            f = _paused_file(run)
            old = json.loads(f.read_text()).get("instances", []) if f.exists() else []
            write_whole(f, json.dumps({"at": time.time(), "instances": sorted(set(old) | set(ids))}))
            c = target.client()
            for i in ids:
                c.pause_workflow(i)
            trace.emit(run, _owner(ids), "safety", "dapr_paused", instances=len(ids), ids=ids)
        except Exception as e:  # noqa: BLE001
            trace.emit(run, "-", "safety", "dapr_pause_failed", error=type(e).__name__)
            ids = []
    if not state():  # Resume came while pausing
        resume_instances(run)
    return ids


def resume_instances(run: str) -> list[str]:
    from . import target

    f = config.RUNS / run / "paused.json"
    with _pause_lock:
        ids = json.loads(f.read_text()).get("instances", []) if f.exists() else []
        done, failed = [], []
        try:
            c = target.client()
            suspended = set(_instances(run, ("SUSPENDED",)))
            for i in sorted(set(ids) | suspended):
                if i not in suspended:  # listed, but its pause never went out (the worker pausing it was
                    failed.append((i, "not_paused"))  # killed first): a resume with no pause before it
                    continue  # would break the instance's replay for good
                err = ""
                for attempt in range(5):  # a resume the engine did not take leaves the run suspended for good
                    try:
                        c.resume_workflow(i)
                        done.append(i)
                        break
                    except Exception as e:  # noqa: BLE001  finished meanwhile, or the engine was busy
                        err = type(e).__name__
                        time.sleep(1.0 + attempt)
                else:
                    failed.append((i, err))
            f.unlink(missing_ok=True)
            # Two Resume callers may race. Only the one with actual work owns a trace event.
            if done or ids or suspended:
                trace.emit(
                    run,
                    _owner(done or ids or suspended),
                    "safety",
                    "dapr_resumed",
                    instances=len(done),
                    not_resumed=failed,
                )
        except Exception as e:  # noqa: BLE001
            trace.emit(run, "-", "safety", "dapr_resume_failed", error=type(e).__name__, resumed=done)
        return done


def wait_while_stopped(run_id: str, instance: str, what: str, line: int | None = None) -> bool:
    """Hold here while the switch is on; True when it held. A worker killed while it waits simply checks
    again when it comes back."""
    spends = what in ("order", "expedite")  # an unreadable shared switch holds what spends money

    def now() -> dict | None:
        return state() or (unsynced() if spends else None)

    s = now()
    if not s:
        return False
    t = time.time()
    trace.emit(run_id, instance, "safety", "held", line=line, what=what, by=s.get("source"), why=s.get("reason"))
    while now():
        time.sleep(0.2)
    trace.emit(run_id, instance, "safety", "released", line=line, what=what, ms=(time.time() - t) * 1000)
    return True


def trip(run_id: str, instance: str, breaker: str, reason: str, line: int | None = None, **facts: object) -> None:
    """Turn the switch on, write a stop report, and hold."""
    s = stop(f"breaker:{breaker}", reason, run_id)
    report = {**s, "breaker": breaker, "instance": instance, **({"line": line} if line is not None else {}), **facts}
    (config.RUNS / run_id).mkdir(parents=True, exist_ok=True)
    (config.RUNS / run_id / f"stop-{time.strftime('%H%M%S')}-{breaker}.json").write_text(
        json.dumps(report, indent=1, default=str)
    )
    trace.emit(run_id, instance, "safety", "kill_switch", line=line, status="tripped", breaker=breaker, why=reason)


def before_order(run_id: str, instance: str, line: int, qty: int, price: float, budget: dict) -> str | None:
    """The breakers checked right before an order Rulegate allowed goes out. Returns why the order
    must not go out at all (over the approved spend, still after a Resume), else None."""
    wait_while_stopped(run_id, instance, "order", line)
    cost = qty * price
    if budget["spent"] + cost > budget["approved"] + 0.01:
        over = f"USD {budget['spent'] + cost:,.2f} would be ordered, USD {budget['approved']:,.2f} approved"
        trip(
            run_id,
            instance,
            "spend",
            over,
            line=line,
            spent=budget["spent"],
            this_order=cost,
            approved=budget["approved"],
        )
        wait_while_stopped(run_id, instance, "order", line)
        return over  # a Resume lets the run go on, never this order: the budget is what the manager approved
    q = _sends[run_id]
    now = time.time()
    with _lock:
        while q and q[0] < now - 60:
            q.popleft()
        n = len(q)
    if n >= MAX_ORDERS_PER_MINUTE:
        trip(
            run_id,
            instance,
            "order_rate",
            f"{n} orders in the last minute, the limit is {MAX_ORDERS_PER_MINUTE}",
            line=line,
        )
        wait_while_stopped(run_id, instance, "order", line)
    return None


def sent(run_id: str) -> None:
    with _lock:
        _sends[run_id].append(time.time())


def supplier_call(ok: bool, run_id: str, instance: str, name: str, line: int | None) -> None:
    """Count supplier calls that failed for good; enough in a row trips the switch."""
    with _lock:
        _errors["n"] = 0 if ok else _errors["n"] + 1
        n = _errors["n"]
    if not ok and n >= MAX_SUPPLIER_ERRORS:
        with _lock:
            _errors["n"] = 0
        trip(run_id, instance, "supplier_errors", f"{n} supplier calls in a row failed ({name})", line=line)


def before_model(run_id: str, instance: str, what: str) -> None:
    wait_while_stopped(run_id, instance, what)
    used = sum(
        (t.get("input_tokens") or 0) + (t.get("output_tokens") or 0) for t in trace.read(run_id) if t["kind"] == "model"
    )
    if used >= MAX_TOKENS_PER_RUN:
        trip(
            run_id, instance, "tokens", f"{used:,} model tokens used, the limit is {MAX_TOKENS_PER_RUN:,}", tokens=used
        )
        wait_while_stopped(run_id, instance, what)


def reports(run_id: str | None = None) -> list[dict]:
    dirs = [config.RUNS / run_id] if run_id else [d for d in config.RUNS.iterdir() if d.is_dir()]
    out = []
    for d in dirs:
        for f in sorted(d.glob("stop-*.json")):
            out.append(json.loads(f.read_text()))
    return sorted(out, key=lambda r: r.get("at", 0))


def main() -> None:
    ap = argparse.ArgumentParser(description="The kill switch: hold every order and model call, or let them go on.")
    ap.add_argument("what", choices=["stop", "resume", "status"])
    ap.add_argument("--reason", default="stopped from the command line")
    ap.add_argument(
        "--run",
        type=run_name.argument,
        help="pause only this run's workflow instances (default: every run that has one going)",
    )
    a = ap.parse_args()
    if a.what == "stop":
        stop("command line", a.reason, a.run)
        print(
            "stopped: every order and model call waits, and the runs' workflow instances are paused, until you resume"
        )
    elif a.what == "resume":
        print("resumed" if resume() else "was not stopped")
    else:
        s = state()
        print(json.dumps({"stopped": bool(s), **(s or {}), "last_reports": reports()[-3:]}, indent=1, default=str))


if __name__ == "__main__":
    main()
