"""What a run leaves behind: runs/<run>/result.json, with what it was made with, how it went and a verdict."""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING, Any

import httpx

from . import config, machine, model, safety, settings, target, trace
from .log import error_code, log, utc_now
from .redact import redact
from .version import code_version

if TYPE_CHECKING:
    from .harness_run import Attempt

# Records written by other processes than the run's workers: the safety switch, the console, the harness.
NOT_A_WORKER = ("safety", "console", "run")


def verdict(r: dict) -> str:
    """PASS: finished, and nothing in its own record is wrong. FAIL: anything else that ran."""
    clean = not (
        r.get("foreign_workers")
        or r.get("stale_instances")
        or r.get("stand_in_answers")
        or not (r.get("replay_check") or {}).get("ok")
    )
    return "PASS" if r["status"] == "COMPLETED" and clean else "FAIL"


def _status_of(st: Any) -> dict | None:  # noqa: ANN401  the SDK's own state object
    """The instance's custom status (JSON written by workflow._status), or None."""
    raw = getattr(st, "serialized_custom_status", None) if st else None
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return {"text": raw}


def at_the_supplier(world: str, what: str) -> list[dict]:
    r = httpx.get(f"{config.DIST_URL}/admin/{what}", params={"world": world}, timeout=30)
    r.raise_for_status()
    return r.json()[what]


def before(run: str) -> dict:
    """What the run is about to be made with; read before it starts, so the load is the load it met."""
    return {
        "schema_version": machine.RESULT_SCHEMA,
        **code_version(),
        "tree": machine.dependencies(),
        "machine": machine.computer(),
        "services": machine.services(),
        **machine.model_in_use(),
        "run_type": settings.find("LA_RUN_TYPE") or ("live" if run.startswith("live-") else "recorded"),
    }


def first_record(run: str, instance: str, made_with: dict, request: str | None) -> None:
    """The run's first trace record: which code, model and prompt it ran with."""
    trace.emit(
        run,
        instance,
        "run",
        "start",
        schema_version=machine.TRACE_SCHEMA,
        run_type=made_with["run_type"],
        commit=made_with["commit"],
        dirty=made_with["dirty"],
        model=made_with["model"],
        prompt_version=made_with["prompt"]["version"],
        request=request,
    )


def _histories(a: Attempt) -> dict[str, int | str]:
    out: dict[str, int | str] = {}
    for i in a.instances:
        try:
            out[i] = len(a.client.get_workflow_history(i))
        except Exception as e:  # noqa: BLE001  the count is a note; the run is over
            out[i] = error_code(e)
    return out


def _to_nasiko(a: Attempt, last_status: str) -> dict:
    """The run's frame spans, sent once it has ended, and the run shown under the agent in Nasiko."""
    if not trace._ENDPOINT:
        return {}
    sent = {}
    for i in a.instances:
        if i == a.instances[-1]:
            status = last_status
        else:
            st = a.client.get_workflow_state(i, fetch_payloads=False)
            status = st.runtime_status.name if st else "UNKNOWN"
        if trace.post(trace.frame_spans(a.run, i, a.boots, a.events, status)):
            sent[i] = trace.trace_id(i)
    out: dict = {"nasiko_traces": sent}  # only the traces Nasiko accepted
    try:  # needs a sign-in
        from . import nasiko

        nasiko.ensure(nasiko.token(), a.instances)
    except Exception as e:  # noqa: BLE001  the run is unaffected; the result says why it is not listed
        out["nasiko_session"] = f"not registered: {error_code(e)}"
    return out


def _who_worked(a: Attempt, tr: list[dict]) -> dict:
    """Workers that did work for this run without being started by it, and records of an instance this
    attempt did not start (an earlier attempt's, replayed). Either one means the run is not clean."""
    work = [t for t in tr if t.get("instance") not in (None, "-")]
    boots = {str(t["boot"]) for t in work if t.get("boot") and t.get("kind") not in NOT_A_WORKER}
    strange = {
        t["instance"]
        for t in work
        if not any(t["instance"] == i or t["instance"].startswith(i + "-") for i in a.instances)
    }
    return {"foreign_workers": sorted(boots - set(a.boots)), "stale_instances": sorted(strange)}


def _replayed(run: str, result: dict) -> dict:
    """The trace checked on its own: hash chain, decisions, approvals, nothing sent twice."""
    from . import replay

    rc = replay.check(run, result=result)
    return {
        "ok": rc["ok"],
        "records": rc["chain"]["records"],
        "last_hash": rc["chain"]["last_hash"],
        "chain_problems": len(rc["chain"]["problems"]),
        "cut_by_kill": len(rc["chain"]["cut_by_kill"]),
        **{
            k: rc[k]
            for k in ("decisions_checked", "decisions_wrong", "orders_not_covered", "sent_twice", "nothing_to_check")
        },
    }


def _timeline(a: Attempt, tr: list[dict], asked: float, ready: float) -> dict:
    """From the request to the first step, so the wait before work starts can be told apart."""
    first = next((t["ts"] for t in tr if t.get("kind") not in NOT_A_WORKER), None)
    return {
        "asked": utc_now(asked),
        "worker_ready": utc_now(ready),
        "scheduled": utc_now(a.t0),
        "first_step": None if first is None else utc_now(first),
        "first_step_after_s": None if first is None else round(first - asked, 1),
    }


def _trouble(run: str, tr: list[dict]) -> dict:
    """What went wrong on the way without ending the run: spans Nasiko did not take, and models that said wait."""
    exports = trace.export_report(run)
    if exports:
        log("trace_export_incomplete", "warning", run=run, counts=exports)
    limited = sum(1 for t in tr if t["kind"] == "model_request" and t.get("http_status") == 429)
    return {"trace_export_failures": exports, "model_rate_limits": limited}


def build(a: Attempt, status: str, made_with: dict, fingerprints: dict, asked: float, ready: float) -> dict:
    """Everything result.json holds, from the engine, the supplier and the trace."""
    from .harness_run import _read_state

    ended = time.time()
    st = _read_state(a.client, a.instances[-1], fetch_payloads=True)
    a.worker.stop()
    world, failure = a.inp["world"], st.failure_details if st else None
    result = {
        **made_with,
        "run": a.run,
        **fingerprints,
        "mode": a.mode,
        "crash": a.opt.crash,
        "po": a.po,
        "world": world,
        "instances": a.instances,
        "boots": a.boots,
        "events": a.events,
        "status": status,
        "started": utc_now(a.t0),
        "ended": utc_now(ended),
        "output": json.loads(st.serialized_output) if st and st.serialized_output else None,
        "failure": f"{failure.error_type}: {redact(failure.message)}" if failure else None,
        "custom_status": _status_of(st),  # the run's last live status, as Dapr kept it
        "manager": a.manager.log,
        "orders": at_the_supplier(world, "orders"),
        "calls": len(at_the_supplier(world, "calls")),
        "history_events": _histories(a),
        "seconds": round(ended - a.t0, 1),
        "time_scale": config.TIME_SCALE,
        "human_scale": config.HUMAN_SCALE,
        "engine": target.describe(a.instances[-1]),
        **_to_nasiko(a, st.runtime_status.name if st else "UNKNOWN"),
    }
    if (rec := target.catalyst_record(a.instances[-1])) is not None:
        (a.folder / "catalyst.json").write_text(json.dumps(rec, indent=1, default=str))
    tr = trace.read(a.run)
    result |= _who_worked(a, tr)
    result["timeline"] = _timeline(a, tr, asked, ready)
    result |= _trouble(a.run, tr)
    result["replay_check"] = _replayed(a.run, result)
    result["tokens"] = trace.token_use(a.run)  # model tokens by action, and the share of the run's budget
    if model.real():  # an answer from the stand-in means a model call failed: the run is not clean
        by_action = result["tokens"].get("by_action") or {}
        result["stand_in_answers"] = sum(x.get("stand_in", 0) for x in by_action.values())
    result["verdict"] = verdict(result)
    safety.write_whole(a.folder / "result.json", json.dumps(result, indent=1, default=str))
    return result
