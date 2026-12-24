"""Trace spans for every action: tool call, Relate query, model call, repair, kept step.

Spans go to runs/<run>/trace.jsonl (always) and, when NASIKO_OTLP_ENDPOINT is set,
to Nasiko as OpenTelemetry spans whose session is the Diagrid instance ID.
Reason codes for anything that runs after a restart:
  MUST_LOOKUP     we do not know whether the order went through
  PRE_ORDER_READ  read price and stock right before ordering (done with or without a crash)
  RATE_LIMIT      retry after 429
  TIMEOUT         retry after a timeout (or a gateway error on an order: look it up first)
  UNAVAILABLE     retry after the supplier answered 503 (it took nothing)
  CHANGED_LINE    this line changed, ask a person
  REPAIR          fix kept progress (sort, fill a gap, de-duplicate, complete a half record)
"""

from __future__ import annotations

import atexit
import contextvars
import fcntl
import hashlib
import json
import os
import re
import threading
import time
import uuid
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx

from . import config, settings, target
from .log import error_code, log
from .version import code_version

BOOT = settings.find("LA_BOOT") or uuid.uuid4().hex[:8]
settings.put("LA_BOOT", BOOT)
_lock = threading.Lock()
REASONS = {
    "MUST_LOOKUP",
    "PRE_ORDER_READ",
    "RATE_LIMIT",
    "TIMEOUT",
    "UNAVAILABLE",
    "CHANGED_LINE",
    "REPAIR",
    "MISSING_ACKS",
    "ACK_ABOVE_APPROVAL",
    "LATE_PART",
}


def path(run_id: str) -> Path:
    p = config.RUNS / run_id
    p.mkdir(parents=True, exist_ok=True)
    return p / "trace.jsonl"


def _of_this_attempt(run_id: str, instance: str) -> bool:
    """True unless the run marks the instances of its current attempt (live-<instance> files, written by
    the harness) and this one is not among them or their child workflows (as activities_base.ctxinfo)."""
    if not instance or instance == "-":
        return True
    live = [p.name[5:] for p in path(run_id).parent.glob("live-*")]
    return not live or any(instance == x or instance.startswith(x + "-") for x in live)


def _made_by() -> dict[str, str]:
    """Which code and which kind of run wrote a record."""
    commit, kind = code_version()["commit"], settings.find("LA_RUN_TYPE")
    out = {"commit": commit[:12]} if isinstance(commit, str) else {}
    return {**out, "run_type": kind} if kind else out


def _write(run_id: str, span: dict) -> None:
    """Adds the record to the run's file, with the hash of the one before it and its own."""
    p = path(run_id)
    # The worker and the harness both write a run's trace; a file lock (released by the system
    # if the holder is killed) keeps each record's prev_hash the hash of the record before it.
    with _lock, open(p, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            size = os.fstat(f.fileno()).st_size
            known = _last.get(run_id)
            span["prev_hash"] = known[0] if known and known[1] == size else _last_hash(p)
            span["hash"] = digest(span)
            cut = not (known and known[1] == size) and size and _ends_cut(p)  # a kill mid-write left no line end
            f.write(("\n" if cut else "") + json.dumps(span, default=str) + "\n")
            f.flush()
            _last[run_id] = (span["hash"], os.fstat(f.fileno()).st_size)
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def emit(
    run_id: str,
    instance: str,
    kind: str,
    name: str,
    *,
    line: int | None = None,
    reason: str | None = None,
    ms: float | None = None,
    status: str = "ok",
    **extra: object,
) -> dict:
    if reason is not None and reason not in REASONS:
        raise ValueError(reason)
    # span_id is random and stored with the record, so the copy sent live and the copy the
    # harness sends again from trace.jsonl after the run are the same span.
    if not _of_this_attempt(run_id, instance):  # an earlier attempt's instance, replayed by a worker:
        extra["stale"] = True  # written and marked, and the run fails (stale_instances)
    _runs_here.add(run_id)
    span: dict = {
        "ts": time.time(),
        "span_id": uuid.uuid4().hex[:16],
        "run": run_id,
        "instance": instance,
        "boot": BOOT,
        "kind": kind,
        "name": name,
        "line": line,
        "reason": reason,
        "ms": ms,
        "status": status,
        **_made_by(),
        **extra,
    }
    _write(run_id, span)
    _export(span)
    return span


# Hash chain: each record carries the hash of the one before it (prev_hash) and its own
# (SHA-256 of the record without `hash`, keys sorted). An edited, removed, reordered or added
# line breaks the chain; `python -m lookagain.replay <run>` checks it. A new worker boot
# continues the chain from the file's last whole record, on a new line. There is no key: the
# chain shows a change to part of the file, and the run's result.json keeps the count and the
# last hash so a cut-off end shows too; whoever can rewrite both files can rewrite the record.
GENESIS = "0" * 64
_last: dict[str, tuple[str, int]] = {}  # run -> (last hash, file size after it)
_runs_here: set[str] = set()  # the runs this process wrote records for


def digest(span: dict) -> str:
    body = {k: v for k, v in span.items() if k != "hash"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _ends_cut(p: Path) -> bool:
    with open(p, "rb") as f:
        f.seek(-1, 2)
        return f.read(1) != b"\n"


def _last_hash(p: Path) -> str:
    """The hash of the file's last whole record (a line cut short by a kill is skipped)."""
    if not p.exists():
        return GENESIS
    for raw in reversed(p.read_text().splitlines()):
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        return rec.get("hash") or digest(rec)
    return GENESIS


@contextmanager
def span(
    run_id: str,
    instance: str,
    kind: str,
    name: str,
    *,
    line: int | None = None,
    reason: str | None = None,
    **facts: object,
) -> Iterator[dict]:
    """One record around a block, with how long it took; what the block puts in the dict it gets is added."""
    t = time.monotonic()  # a clock nobody can set back
    holder: dict = {}
    status = "ok"
    try:
        yield holder
    except Exception as e:  # recorded, then re-raised
        status = f"error:{type(e).__name__}"
        raise
    finally:
        more = {"line": line, "reason": reason, "status": status, **facts, **holder}
        emit(run_id, instance, kind, name, ms=(time.monotonic() - t) * 1000, **more)


def read(run_id: str) -> list[dict]:
    p = path(run_id)
    if not p.exists():
        return []
    out = []
    for raw in p.read_text().splitlines():
        try:
            out.append(json.loads(raw))
        except ValueError:  # empty, or cut short by a kill while it was written
            continue
    return out


# --- export to Nasiko over OTLP/HTTP (JSON) ------------------------------------------
# NASIKO_OTLP_ENDPOINT is the OTLP traces URL of a Nasiko server's collector, for a
# self-hosted one http://127.0.0.1:4318/v1/traces (scripts/nasiko.sh). One Dapr workflow
# instance is one trace (its id is derived from the instance id, so a reviewer can go from
# the Diagrid run to the Nasiko trace and back); under it, one span per worker boot, and under
# each boot every tool call, Relate query, model call, repair and kept step. A retried call
# (429, timeout) and a failed one carry status ERROR, which Nasiko marks with a red dot.
_ENDPOINT = settings.find("NASIKO_OTLP_ENDPOINT")
_HEADERS = settings.text("NASIKO_OTLP_HEADERS")  # "key=value,key2=value2"
_queue: list[dict] = []
_cv = threading.Condition()
SERVICE = "look-again"


def run_instance(instance: str) -> str:
    """A child workflow belongs to its parent's run: one per change (-L131) or uncertain order (-U140), the
    delivery tracker (`<instance>-ctb`) and one per late part (`<instance>-ctb-R002`)."""
    return re.sub(r"(-[LU]\d{3}|-ctb(-R\d{3})?)$", "", instance)


def trace_id(instance: str) -> str:
    return uuid.uuid5(uuid.NAMESPACE_URL, f"look-again/{run_instance(instance)}").hex


def _sid(*parts: object) -> str:
    return uuid.uuid5(uuid.NAMESPACE_URL, "/".join(map(str, parts))).hex[:16]


# The Dapr instance the current activity works for, so a call that leaves this process (a model
# call through Nasiko's LLM router, a memory read through its MCP gateway) can carry a W3C
# traceparent naming the instance's trace. Set by the activities around those calls; a context
# variable, so each thread of draft_po's pool sets its own.
_current: contextvars.ContextVar[str | None] = contextvars.ContextVar("look_again_instance", default=None)
_po: contextvars.ContextVar[str | None] = contextvars.ContextVar("look_again_po", default=None)


@contextmanager
def for_instance(instance: str, po: str | None = None) -> Iterator[None]:
    tok, tok_po = _current.set(instance), _po.set(po)
    try:
        yield
    finally:
        _current.reset(tok)
        _po.reset(tok_po)


def current_instance() -> str | None:
    return _current.get()


def current_po() -> str | None:
    """The PO of the activity making the call: the only one the crew's search may read."""
    return _po.get()


def traceparent(instance: str | None = None) -> str | None:
    """`00-<trace id of the instance>-<its worker-boot span>-01`: what Nasiko records for the call
    then sits under this boot's span in the instance's trace. None outside an activity."""
    inst = instance or _current.get()
    if not inst:
        return None
    return f"00-{trace_id(inst)}-{_sid(run_instance(inst), 'boot', BOOT)}-01"


def _val(v: object) -> dict:
    if isinstance(v, bool):
        return {"boolValue": v}
    if isinstance(v, int):
        return {"intValue": str(v)}
    if isinstance(v, float):
        return {"doubleValue": v}
    return {"stringValue": v if isinstance(v, str) else json.dumps(v)}


def _attributes(**values: object) -> list[dict]:
    return [{"key": k, "value": _val(v)} for k, v in values.items() if v is not None]


def _nano(seconds: float) -> str:
    return str(int(seconds * 1e9))


# Fields of a record a reader of Nasiko's copy may want to filter by.
_SHOWN = ("line", "reason", "status", "dist", "ask", "from_boot", "attempt", "how", "run_type", "commit")
_MODEL_SHOWN = (
    *("prompt_chars", "answer_chars", "agent_calls", "prompt_version", "prompt_hash", "answered_by"),
    *("cached_tokens", "thinking_tokens", "calls_without_usage", "fallback", "error_category", "error_status"),
)
_REQUEST_SHOWN = (
    *("request", "model", "answered_by", "http_status", "category", "refused", "finish", "waited_ms", "check_ms"),
    *("input_tokens", "output_tokens", "cached_tokens", "thinking_tokens"),
)


def _model_attributes(sp: dict) -> dict:
    """The OpenTelemetry names for a model call, so Nasiko counts and prices it."""
    attrs = {f"look_again.{k}": sp.get(k) for k in _MODEL_SHOWN}
    attrs["gen_ai.agent.name"] = sp.get("agent")
    if sp.get("rejected"):
        attrs["look_again.refused"] = ",".join(r.get("why", "") for r in sp["rejected"])
    if sp.get("provider") == "nasiko":
        # Nasiko's LLM router answered and recorded the call itself (its gen_ai.chat span, with the
        # tokens and price, sits under this boot): this span keeps the tokens as our own numbers
        # only, so Nasiko does not price the same call twice.
        attrs["look_again.provider"] = "nasiko"
        attrs |= {f"look_again.{k}": sp.get(k) for k in ("model", "input_tokens", "output_tokens")}
        return attrs
    attrs |= {
        "gen_ai.operation.name": "chat",
        "gen_ai.request.model": sp.get("model") or "stand-in",
        "gen_ai.provider.name": sp.get("provider") or "stand-in",
    }
    attrs |= {f"gen_ai.usage.{k}": sp.get(k) for k in ("input_tokens", "output_tokens")}
    return attrs


def _span_name(sp: dict) -> str:
    what = f"agent {sp['agent']}" if sp.get("agent") else f"{sp['kind']} {sp['name']}"
    return what + (f" line {sp['line']}" if sp.get("line") else "")


def _failed(sp: dict) -> bool:
    return str(sp.get("status", "ok")).startswith("error") or sp.get("reason") in (
        "RATE_LIMIT",
        "TIMEOUT",
        "UNAVAILABLE",
    )


def otlp_span(sp: dict) -> dict:
    """One trace.jsonl record as an OTLP span (JSON encoding). Its span id is the start of the record's
    hash, so Nasiko's copy of the trace is a witness to every record's content:
    python -m lookagain.replay <run> --nasiko (nasiko.witness). One request to a model service sits
    under the task it was made for."""
    end = sp.get("ended") or sp["ts"]
    attrs = {
        "session.id": run_instance(sp["instance"]),
        "dapr.workflow.instance_id": sp["instance"],
        **{f"look_again.{k}": sp[k] for k in ("run", "boot", "kind")},
        **{f"look_again.{k}": sp.get(k) for k in _SHOWN},
    }
    if sp["kind"] == "model":
        attrs |= _model_attributes(sp)
    elif sp["kind"] == "model_request":
        attrs |= {f"look_again.{k}": sp.get(k) for k in _REQUEST_SHOWN}
    elif sp["kind"] in ("tool", "relate"):
        attrs["gen_ai.tool.name"] = f"{sp['kind']}.{sp['name']}"
    sid = (sp.get("hash") or "")[:16] or sp.get("span_id")
    sid = sid or _sid(sp["instance"], sp["boot"], repr(sp["ts"]), sp["kind"], sp["name"], sp.get("line"))
    status = {"code": 2, "message": sp.get("reason") or sp.get("status")} if _failed(sp) else {"code": 1}
    return {
        "traceId": trace_id(sp["instance"]),
        "spanId": sid,
        "parentSpanId": sp.get("task") or _sid(run_instance(sp["instance"]), "boot", sp["boot"]),
        "name": _span_name(sp),
        "kind": 3 if sp["kind"] in ("tool", "relate", "model", "model_request") else 1,
        "startTimeUnixNano": _nano(end - (sp.get("ms") or 0) / 1000),
        "endTimeUnixNano": _nano(end),
        "attributes": _attributes(**attrs),
        "status": status,
    }


def _bounds(spans: list[dict]) -> tuple[float, float]:
    return min(s["ts"] - (s.get("ms") or 0) / 1000 for s in spans), max(s["ts"] for s in spans)


def _boot_span(instance: str, number: int, boot: str, mine: list[dict], killed_at: float | None) -> dict:
    """One worker boot. `killed_at`: when the harness killed it; None for the last one."""
    start, end = _bounds(mine)
    killed = killed_at is not None
    return {
        "traceId": trace_id(instance),
        "spanId": _sid(instance, "boot", boot),
        "parentSpanId": _sid(instance, "root"),
        "name": f"worker boot {number} ({boot})" + (" killed" if killed else ""),
        "kind": 1,
        "startTimeUnixNano": _nano(start),
        "endTimeUnixNano": _nano(max(end, killed_at) if killed_at is not None else end),
        "attributes": _attributes(
            **{"look_again.boot": boot, "session.id": instance, "look_again.spans": len(mine)},
        ),
        "status": {"code": 2, "message": "worker killed (SIGKILL)"} if killed else {"code": 1},
    }


def frame_spans(run_id: str, instance: str, boots: list[str], events: list[dict], status: str) -> list[dict]:
    """Written once the run is over, when start and end times are known: the instance's root
    span, one span per worker boot that worked on it, then every recorded span of the instance
    again (a worker killed with SIGKILL cannot send what it had queued; trace.jsonl has it all).
    A killed boot's span ends at its kill; the last one at its last span."""
    spans = [s for s in read(run_id) if run_instance(s["instance"]) == instance]  # with its child workflows
    if not spans:
        return []
    t0, t1 = _bounds(spans)
    kills = sorted(e["ts"] for e in events if e["what"] == "crash")
    facts = {
        "session.id": instance,
        "dapr.workflow.instance_id": instance,
        "look_again.run": run_id,
        "look_again.boots": len(boots),
        "look_again.result": status,
        "look_again.crashes": sum(1 for k in kills if t0 <= k <= t1),
    }
    root = {
        "traceId": trace_id(instance),
        "spanId": _sid(instance, "root"),
        "name": f"purchase_run {instance}",
        "kind": 1,
        "startTimeUnixNano": _nano(t0),
        "endTimeUnixNano": _nano(t1),
        "attributes": _attributes(**facts),
        "status": {"code": 1 if status == "COMPLETED" else 2},
    }
    out = [root]
    for i, b in enumerate(boots):
        mine = [s for s in spans if s["boot"] == b]
        if not mine:
            continue
        last = _bounds(mine)[1]
        killed_at = next((k for k in kills if k >= last), last) if i < len(boots) - 1 else None
        out.append(_boot_span(instance, i + 1, b, mine, killed_at))
    return out + [otlp_span(s) for s in spans]


def environment() -> str:
    """Where this ran, so an exam, a local run and a run on Catalyst can be told apart: exam, catalyst or local."""
    if settings.find("LA_RUN_TYPE") == "exam":
        return "exam"
    return "catalyst" if target.name() == "catalyst" else "local"


def _body(spans: list[dict]) -> dict:
    who = {
        "service.name": SERVICE,
        "service.version": code_version()["commit"] or "unknown",
        "deployment.environment": environment(),
    }
    return {
        "resourceSpans": [
            {
                "resource": {"attributes": _attributes(**who)},
                "scopeSpans": [{"scope": {"name": "lookagain.trace"}, "spans": spans}],
            }
        ]
    }


# --- what did not reach Nasiko, by cause ------------------------------------------------
# A cause is an HTTP status ("429"), an error's type ("ConnectError"), "queue_full" or
# "unsent_at_exit". The local trace file has every record whatever happens here.
_failures: Counter[str] = Counter()
_failures_lock = threading.Lock()


def _missed(cause: str, n: int = 1) -> None:
    """Count it, and keep the count beside each run this process works on (a kill would lose it)."""
    with _failures_lock:
        _failures[cause] += n
        said = json.dumps({"boot": BOOT, "failures": dict(_failures)})
    for run_id in sorted(r for r in _runs_here if not r.startswith("_")):
        (path(run_id).parent / f"trace-export-{BOOT}.json").write_text(said)


def export_failures() -> dict[str, int]:
    """This process's failed sends, by cause. For 400, 401 and the like it counts spans given up; for a
    cause that is tried again (429, 5xx, no connection), the tries."""
    with _failures_lock:
        return dict(_failures)


def export_report(run_id: str) -> dict[str, int]:
    """The same, summed over every worker boot of one run."""
    out: Counter[str] = Counter()
    for f in (config.RUNS / run_id).glob("trace-export-*.json"):
        try:
            out.update(json.loads(f.read_text())["failures"])
        except (ValueError, KeyError):  # cut short by a kill: the next failure writes it whole again
            continue
    return dict(out)


def unsent() -> int:
    """Spans still waiting for another try."""
    with _cv:
        return len(_queue)


def post(spans: list[dict]) -> bool:
    """Send spans now (used for the frame spans and by the background sender)."""
    return _post(spans) == len(spans) if _ENDPOINT and spans else False


BATCH = 200  # spans in one request


def _post(spans: list[dict]) -> int:
    """How many of the spans were sent, in order; tracing never stops the workflow (the local
    file is the record), so a failure only stops this attempt."""
    headers = dict(h.split("=", 1) for h in _HEADERS.split(",") if "=" in h)
    sent = 0
    try:
        for i in range(0, len(spans), BATCH):
            some = spans[i : i + BATCH]
            r = httpx.post(_ENDPOINT or "", json=_body(some), headers=headers, timeout=5)
            if 400 <= r.status_code < 500 and r.status_code not in (408, 429):
                _missed(str(r.status_code), len(some))  # refused for good: no retry
            else:
                r.raise_for_status()
            sent = i + len(some)
    except Exception as e:  # noqa: BLE001  counted and logged; the spans are kept for another try
        status = e.response.status_code if isinstance(e, httpx.HTTPStatusError) else None
        _missed(str(status) if status else type(e).__name__)
        log("trace_not_sent", "warning", code=error_code(e), waiting=len(spans) - sent)
    return sent


KEEP_UNSENT = 50_000  # spans kept for another try while Nasiko's trace store is down or restarting


def _keep_newest() -> None:
    """Called with the queue locked: past the limit the oldest spans go, and are counted."""
    over = len(_queue) - KEEP_UNSENT
    if over > 0:
        del _queue[:over]
        _missed("queue_full", over)


def _send_queue() -> bool:
    """Send what waits. False when some of it is still waiting."""
    with _cv:
        batch = _queue[:]
        _queue.clear()
    sent = _post(batch) if batch else 0
    if sent == len(batch):
        return True
    with _cv:  # the store is down: keep the rest, in order, and try again a little later
        _queue[:0] = batch[sent:]
        _keep_newest()
    return False


def _sender() -> None:
    wait = 0.5
    while True:
        with _cv:
            while not _queue:
                _cv.wait()
        wait = 0.5 if _send_queue() else min(wait * 2, 10.0)
        time.sleep(wait)


def close() -> None:
    """At the end of a process: one last try for what waits, then say what did not arrive."""
    if not _ENDPOINT:
        return
    if not _send_queue():
        _missed("unsent_at_exit", unsent())
    if failed := export_failures():
        log("trace_export_failures", "warning", **{"by_cause": failed})


if _ENDPOINT:
    threading.Thread(target=_sender, daemon=True, name="nasiko-otlp").start()
    atexit.register(close)


def _export(sp: dict) -> None:
    if not _ENDPOINT:
        return
    with _cv:
        _queue.append(otlp_span(sp))
        _keep_newest()
        _cv.notify()


def token_use(run_id: str) -> dict:
    """The run's model tokens and time by action (see trace_stats)."""
    from . import trace_stats

    return trace_stats.token_use(run_id)


def run_shape(run_id: str) -> dict:
    """What the run waited for (see trace_stats)."""
    from . import trace_stats

    return trace_stats.run_shape(run_id)
