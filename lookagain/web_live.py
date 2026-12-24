"""The live run page: what the run is doing now, starting one, and pulling its plug. The state is read
from the run's own trace, the graph and the simulated supplier."""

from __future__ import annotations

import secrets
import threading
import time
from collections import Counter

import httpx
from fastapi import APIRouter, Request

from . import config, graph, safety, trace, web_state
from .bom import BY_LINE
from .log import error_code, log, utc_now
from .schemas import ApiError, LiveIn, LiveOut, PlugIn, PlugOut
from .version import code_version
from .web_state import GRAPH_ERRORS, LIVE, LOCK

router = APIRouter()


def supplier_orders(run: str) -> list[dict] | None:
    """The supplier's own order book for this run, or None when it did not answer with one."""
    try:
        r = httpx.get(f"{config.DIST_URL}/admin/orders", params={"world": run}, timeout=5)
        r.raise_for_status()
        orders = r.json()["orders"]
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as e:
        log("supplier_book_unreadable", "warning", run=run, code=error_code(e))
        return None
    want = {"line": int, "dist": str, "order_id": int}
    if not isinstance(orders, list) or any(
        not isinstance(o, dict) or any(not isinstance(o.get(k), t) for k, t in want.items()) for o in orders
    ):
        log("supplier_book_unreadable", "warning", run=run, code="WRONG_SHAPE")
        return None
    return orders


def _recovered(orders: list[dict], looked: dict, same: Counter) -> dict[int, int]:
    """A lookup can be empty, in progress, or in conflict: only a receipt that still matches the same
    line, supplier and order in the current book counts as a recovered order."""
    found = {}
    for o in orders:
        seen = looked.get((o["line"], o["dist"]), {})
        if (
            seen.get("status") == "ok"
            and seen.get("found") == 1
            and same[o["line"], o["dist"]] == 1
            and "processing" not in seen.get("found_status", [])
            and seen.get("order_ids") == [o["order_id"]]
        ):
            found[o["line"]] = o["order_id"]
    return found


def _line_states(tr: list[dict], asked: list[int], found: dict[int, int]) -> dict[int, str]:
    begun = {t["line"] for t in tr if t["kind"] == "relate" and t["name"] == "order_begin"}
    done = {  # a half-sent order is completed by the repair after its lookup
        t["line"]
        for t in tr
        if (t["kind"] == "relate" and t["name"] == "order_complete") or (t["kind"] == "repair" and t.get("line"))
    }
    out = {}
    for ln in sorted(BY_LINE):
        if ln in done:
            out[ln] = "repaired" if ln in found else "ordered"
        else:
            out[ln] = "asked" if ln in asked else "pending" if ln in begun else "not_ordered"
    return out


def _asked_lines(asks: list[dict], event: str) -> list[int]:
    return sorted({ln for a in asks if a.get("event") == event for ln in (a.get("lines") or [])})


def _open_asks(run: str) -> list[dict] | None:
    """The run's open questions; None when Relate did not answer, which is not the same as none."""
    try:
        return graph.asks_open(f"24117-{run}")
    except GRAPH_ERRORS as e:
        log("relate_failed", "warning", run=run, code=error_code(e))
        return None


def _clock(ev: list[dict], tr: list[dict], t0: float) -> dict:
    """When it crashed and came back, and the model tokens on each side of the first crash."""
    crashes = [e["ts"] - t0 for e in ev if e["what"] == "crash"]
    restarts = [e["ts"] - t0 for e in ev if e["what"] == "restart"]
    first = crashes[0] + t0 if crashes else None
    tokens = {"before": 0, "after": 0}
    for t in tr:
        if t["kind"] == "model":
            side = "after" if first and t["ts"] >= first else "before"
            tokens[side] += (t.get("input_tokens") or 0) + (t.get("output_tokens") or 0)
    after = next((t for t in tr if restarts and t["ts"] - t0 >= restarts[-1] and t["kind"] != "kept"), None)
    step = next((t["name"] for t in reversed(tr) if t["kind"] == "crash" and t["name"].startswith("after_send:")), None)
    return {
        "crash_line": int(step.split(":")[1]) if step else None,
        "now": round(time.time() - t0, 2),
        "crashes": [round(c, 2) for c in crashes],
        "restarts": [round(r, 2) for r in restarts],
        "first_after": round(after["ts"] - t0, 2) if after else None,
        "tokens": tokens,
    }


def _versions() -> dict:
    return {"commit": code_version()["commit"], "utc": utc_now()}


@router.get("/api/live")
def live() -> dict:
    """What the live run page draws: per-line state, phase and the run's clock."""
    with LOCK:
        run, h, error = web_state.current_run(), LIVE["h"], LIVE["error"]
        thread = LIVE["thread"]
        alive = bool(thread and thread.is_alive())
        restored = bool(run and not LIVE["run"])  # an earlier console started it
    stopped = safety.state()
    stop = {"stopped": stopped, "stop_sync": None if stopped else safety.unsynced()}
    if not run:
        return {"running": False, **stop, **_versions()}
    tr = trace.read(run) if (config.RUNS / run / "trace.jsonl").exists() else []
    t0 = h.get("t0") or (tr[0]["ts"] if tr else time.time())
    ev = list(h.get("events", []))
    questions, orders = _open_asks(run), supplier_orders(run)
    asks = questions or []
    looked = {(t["line"], t.get("dist", "dk")): t for t in tr if t["kind"] == "step" and t["name"] == "lookup_order"}
    per_line: dict[int, list] = {}
    for o in orders or []:
        per_line.setdefault(o["line"], []).append(o["order_id"])
    same = Counter((o["line"], o["dist"]) for o in orders or [])  # a split across two suppliers is not a duplicate
    found = _recovered(orders or [], looked, same)
    worker = h.get("worker")
    down = bool(worker and worker.p and worker.p.poll() is not None and alive)
    finish = next((e for e in reversed(ev) if e["what"] == "finished"), None)
    clock = _clock(ev, tr, t0)
    if finish or (not alive and tr):
        phase = "done"
    else:
        phase = "down" if down else "waiting" if asks else "back" if clock["crashes"] else "running"
    deliveries = next((t for t in reversed(tr) if t["kind"] == "step" and t["name"] == "delivery_status"), None)
    asked = _asked_lines(asks, "decision")
    return {
        "running": alive,
        "run": run,
        "restored": restored,
        "instance": h.get("instance"),
        "error": error,
        "phase": phase,
        "completed": bool(finish and finish["status"] == "COMPLETED"),
        **stop,
        **_versions(),
        **clock,
        "boots": list(h.get("boots", [])),
        "lines": _line_states(tr, asked, found),
        "questions_available": questions is not None,
        "asked": asked,
        "late": _asked_lines(asks, "replan"),
        "deliveries": {k: deliveries.get(k) for k in ("lines_received", "bikes_buildable", "done")}
        if deliveries
        else None,
        "offers_read": len({t["line"] for t in tr if t["kind"] == "step" and t["name"] == "read_offer:approval"}),
        "signing": any(a.get("event") in ("po_approval", "director_approval") for a in asks),
        "orders": per_line,
        "looked_up": sorted({ln for ln, _ in looked}),
        "found_orders": found,
        "supplier_available": orders is not None,
        "missing_lines": None if orders is None else sorted(set(BY_LINE) - per_line.keys()),
        "duplicates": None if orders is None else sorted({ln for (ln, _d), c in same.items() if c > 1}),
        "kept": sum(1 for t in tr if t["kind"] == "kept" and t["name"] == "place_order"),
    }


@router.post("/api/live", status_code=202)
def start_live(body: LiveIn, request: Request) -> LiveOut:
    """Start one live run and answer at once. The presenter can opt into the line-123 breakpoint."""
    with LOCK:  # the busy check and the start are one step, also for two requests at once
        return start(body, request.state.request_id)


def why_it_ended(run: str, e: Exception) -> str:
    """The sentence the page shows when a live run stops on an error."""
    log("live_run_failed", "error", run=run, code=error_code(e))
    if isinstance(e, httpx.ConnectError):
        return (
            "The simulated supplier is not answering: start the services with scripts/stack.sh up, "
            "then press Start again."
        )
    if isinstance(e, httpx.HTTPStatusError):
        return (
            f"A service answered {e.response.status_code}. Look in runs/logs, start the services again with "
            "scripts/stack.sh up, then press Start again."
        )
    if isinstance(e, GRAPH_ERRORS) and not isinstance(e, TimeoutError):
        return "Relate is not answering: start the services with scripts/stack.sh up, then press Start again."
    if isinstance(e, (RuntimeError, TimeoutError)):  # raised by the harness with a sentence written for the page
        return (str(e).splitlines() or [type(e).__name__])[0][:300]
    return (
        f"The run stopped on an error ({type(e).__name__}). Look in runs/logs and the console's output, "
        "then press Start again."
    )


def start(body: LiveIn, request_id: str | None = None) -> LiveOut:
    from . import harness

    if before := web_state.run_of_operation(body.operation_id):
        return LiveOut(run=before, operation_id=body.operation_id)
    if LIVE["thread"] and LIVE["thread"].is_alive():
        raise ApiError(409, "RUN_GOING", "a run is already going")
    run = f"live-{time.strftime('%H%M%S')}-{secrets.token_hex(5)}"
    h: dict = {"request": request_id}
    LIVE.update(run=run, error=None, h=h)

    def go() -> None:
        try:
            harness.run_one(
                body.mode,
                run,
                crash=True,
                manager_delay=body.manager_delay,
                live=h,
                kills=[harness.KILL_POINT] if body.break_at_123 else None,
                phone=body.phone,
            )
        except Exception as e:  # whatever ends the run is said on the page and logged by its type
            LIVE["error"] = why_it_ended(run, e)

    web_state.remember(run, body.operation_id)
    LIVE["thread"] = threading.Thread(target=go, daemon=True)
    LIVE["thread"].start()
    log("live_run_started", run=run, request=request_id, mode=body.mode)
    return LiveOut(run=run, operation_id=body.operation_id)


@router.post("/api/live/plug")
def pull_plug(body: PlugIn) -> PlugOut:
    """Kill the live worker: right after the next order goes out ("next_send"), or now."""
    with LOCK:
        run, thread = LIVE["run"], LIVE["thread"]
        if not (run and thread and thread.is_alive()):
            raise ApiError(409, "NO_LIVE_RUN", "no live run")
        if body.run not in (None, run):
            raise ApiError(409, "RUN_CHANGED", "the live run changed; reload before pulling the plug")
        if body.when == "now":
            LIVE["h"]["kill_now"] = True
        else:
            folder = config.RUNS / run
            if not folder.is_dir():
                raise ApiError(409, "WORKER_STARTING", "the worker is starting; try again shortly")
            (folder / "kill-next-send").write_text("armed")
    log("plug_pulled", run=run, when=body.when)
    return PlugOut(armed=True)
