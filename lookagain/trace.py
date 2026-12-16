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

import contextvars
import fcntl
import json
import os
import re
import threading
import time
import uuid
from contextlib import contextmanager

from . import config

BOOT = os.environ.get("LA_BOOT") or uuid.uuid4().hex[:8]
os.environ["LA_BOOT"] = BOOT
_lock = threading.Lock()
REASONS = {"MUST_LOOKUP", "PRE_ORDER_READ", "RATE_LIMIT", "TIMEOUT", "UNAVAILABLE", "CHANGED_LINE", "REPAIR", "MISSING_ACKS", "ACK_ABOVE_APPROVAL", "LATE_PART"}


def path(run_id: str):
    p = config.RUNS / run_id
    p.mkdir(parents=True, exist_ok=True)
    return p / "trace.jsonl"


def _of_this_attempt(run_id: str, instance: str) -> bool:
    """True unless the run marks the instances of its current attempt (live-<instance> files, written by
    the harness) and this one is not among them or their child workflows (as activities._ctxinfo)."""
    if not instance or instance == "-":
        return True
    live = [p.name[5:] for p in path(run_id).parent.glob("live-*")]
    return not live or any(instance == x or instance.startswith(x + "-") for x in live)


def emit(run_id: str, instance: str, kind: str, name: str, *, line: int | None = None,
         reason: str | None = None, ms: float | None = None, status: str = "ok", **extra) -> dict:
    if reason is not None and reason not in REASONS:
        raise ValueError(reason)
    # span_id is random and stored with the record, so the copy sent live and the copy the
    # harness sends again from trace.jsonl after the run are the same span.
    if not _of_this_attempt(run_id, instance):   # an earlier attempt's instance, replayed by a worker:
        extra["stale"] = True                      # written and marked, and the run fails (stale_instances)
    span = {"ts": time.time(), "span_id": uuid.uuid4().hex[:16], "run": run_id, "instance": instance,
            "boot": BOOT, "kind": kind, "name": name, "line": line, "reason": reason, "ms": ms, "status": status, **extra}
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
            cut = not (known and known[1] == size) and size and _ends_cut(p)   # a kill mid-write left no line end
            f.write(("\n" if cut else "") + json.dumps(span, default=str) + "\n")
            f.flush()
            _last[run_id] = (span["hash"], os.fstat(f.fileno()).st_size)
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)
    _export(span)
    return span


# Hash chain: each record carries the hash of the one before it (prev_hash) and its own
# (SHA-256 of the record without `hash`, keys sorted). An edited, removed, reordered or added
# line breaks the chain; `python -m lookagain.replay <run>` checks it. A new worker boot
# continues the chain from the file's last whole record, on a new line. There is no key: the
# chain shows a change to part of the file, and the run's result.json keeps the count and the
# last hash so a cut-off end shows too; whoever can rewrite both files can rewrite the record.
GENESIS = "0" * 64
_last: dict[str, tuple[str, int]] = {}   # run -> (last hash, file size after it)


def digest(span: dict) -> str:
    import hashlib
    body = {k: v for k, v in span.items() if k != "hash"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _ends_cut(p) -> bool:
    with open(p, "rb") as f:
        f.seek(-1, 2)
        return f.read(1) != b"\n"


def _last_hash(p) -> str:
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
def span(run_id: str, instance: str, kind: str, name: str, **kw):
    t = time.time()
    holder: dict = {}
    try:
        yield holder
    except Exception as e:  # recorded, then re-raised
        emit(run_id, instance, kind, name, ms=(time.time() - t) * 1000, status=f"error:{type(e).__name__}",
             **{**kw, **holder})
        raise
    emit(run_id, instance, kind, name, ms=(time.time() - t) * 1000, **{**kw, **holder})


def read(run_id: str) -> list[dict]:
    p = path(run_id)
    if not p.exists():
        return []
    out = []
    for raw in p.read_text().splitlines():
        try:
            out.append(json.loads(raw))
        except ValueError:   # empty, or cut short by a kill while it was written
            continue
    return out


# --- export to Nasiko over OTLP/HTTP (JSON) ------------------------------------------
# NASIKO_OTLP_ENDPOINT is the OTLP traces URL of a Nasiko server's collector, for a
# self-hosted one http://127.0.0.1:4318/v1/traces (scripts/nasiko.sh). One Dapr workflow
# instance is one trace (its id is derived from the instance id, so a reviewer can go from
# the Diagrid run to the Nasiko trace and back); under it, one span per worker boot, and under
# each boot every tool call, Relate query, model call, repair and kept step. A retried call
# (429, timeout) and a failed one carry status ERROR, which Nasiko marks with a red dot.
_ENDPOINT = os.environ.get("NASIKO_OTLP_ENDPOINT")
_HEADERS = os.environ.get("NASIKO_OTLP_HEADERS", "")  # "key=value,key2=value2"
_queue: list = []
_cv = threading.Condition()
SERVICE = "look-again"


def run_instance(instance: str) -> str:
    """A child workflow belongs to its parent's run: one per change (-L131) or uncertain order (-U140), the
    delivery tracker (`<instance>-ctb`) and one per late part (`<instance>-ctb-R002`)."""
    return re.sub(r"(-[LU]\d{3}|-ctb(-R\d{3})?)$", "", instance)


def trace_id(instance: str) -> str:
    return uuid.uuid5(uuid.NAMESPACE_URL, f"look-again/{run_instance(instance)}").hex


def _sid(*parts) -> str:
    return uuid.uuid5(uuid.NAMESPACE_URL, "/".join(map(str, parts))).hex[:16]


# The Dapr instance the current activity works for, so a call that leaves this process (a model
# call through Nasiko's LLM router, a memory read through its MCP gateway) can carry a W3C
# traceparent naming the instance's trace. Set by the activities around those calls; a context
# variable, so each thread of draft_po's pool sets its own.
_current: contextvars.ContextVar[str | None] = contextvars.ContextVar("look_again_instance", default=None)
_po: contextvars.ContextVar[str | None] = contextvars.ContextVar("look_again_po", default=None)


@contextmanager
def for_instance(instance: str, po: str | None = None):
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


def _val(v):
    if isinstance(v, bool):
        return {"boolValue": v}
    if isinstance(v, int):
        return {"intValue": str(v)}
    if isinstance(v, float):
        return {"doubleValue": v}
    return {"stringValue": v if isinstance(v, str) else json.dumps(v)}


def otlp_span(sp: dict) -> dict:
    """One trace.jsonl record as an OTLP span (JSON encoding)."""
    end = sp["ts"]
    start = end - (sp.get("ms") or 0) / 1000
    attrs = {"session.id": run_instance(sp["instance"]), "dapr.workflow.instance_id": sp["instance"],
             "look_again.run": sp["run"], "look_again.boot": sp["boot"], "look_again.kind": sp["kind"]}
    for k in ("line", "reason", "status", "dist", "ask", "from_boot", "attempt", "how"):
        if sp.get(k) is not None:
            attrs[f"look_again.{k}"] = sp[k]
    if sp["kind"] == "model" and sp.get("provider") == "nasiko":
        # Nasiko's LLM router answered and recorded the call itself (its gen_ai.chat span, with the
        # tokens and price, sits under this boot): this span keeps the tokens as our own numbers
        # only, so Nasiko does not price the same call twice.
        attrs.update({"look_again.model": sp.get("model"), "look_again.provider": "nasiko",
                      "look_again.prompt_chars": sp.get("prompt_chars"), "look_again.answer_chars": sp.get("answer_chars"),
                      "look_again.input_tokens": sp.get("input_tokens"), "look_again.output_tokens": sp.get("output_tokens"),
                      "gen_ai.agent.name": sp.get("agent"), "look_again.agent_calls": sp.get("agent_calls")})
    elif sp["kind"] == "model":
        attrs.update({"gen_ai.operation.name": "chat", "gen_ai.request.model": sp.get("model") or "stand-in",
                      "gen_ai.provider.name": sp.get("provider") or "stand-in",
                      "look_again.prompt_chars": sp.get("prompt_chars"), "look_again.answer_chars": sp.get("answer_chars"),
                      "gen_ai.agent.name": sp.get("agent"), "look_again.agent_calls": sp.get("agent_calls")})
        if sp.get("input_tokens") is not None:
            attrs["gen_ai.usage.input_tokens"] = sp["input_tokens"]
            attrs["gen_ai.usage.output_tokens"] = sp["output_tokens"]
    elif sp["kind"] in ("tool", "relate"):
        attrs["gen_ai.tool.name"] = f"{sp['kind']}.{sp['name']}"
    failed = str(sp.get("status", "ok")).startswith("error") or sp.get("reason") in ("RATE_LIMIT", "TIMEOUT", "UNAVAILABLE")
    status = {"code": 2, "message": sp.get("reason") or sp.get("status")} if failed else {"code": 1}
    # A hashed record's span id is the start of its hash, so Nasiko's copy of the trace is a witness
    # to every record's content: python -m lookagain.replay <run> --nasiko (nasiko.witness).
    sid = (sp["hash"][:16] if sp.get("hash") else None) or sp.get("span_id") \
        or _sid(sp["instance"], sp["boot"], repr(sp["ts"]), sp["kind"], sp["name"], sp.get("line"))
    return {"traceId": trace_id(sp["instance"]), "spanId": sid,
            "parentSpanId": _sid(run_instance(sp["instance"]), "boot", sp["boot"]),
            "name": (f"agent {sp['agent']}" if sp.get("agent") else f"{sp['kind']} {sp['name']}")
                    + (f" line {sp['line']}" if sp.get("line") else ""),
            "kind": 3 if sp["kind"] in ("tool", "relate", "model") else 1,
            "startTimeUnixNano": str(int(start * 1e9)), "endTimeUnixNano": str(int(end * 1e9)),
            "attributes": [{"key": k, "value": _val(v)} for k, v in attrs.items() if v is not None],
            "status": status}


def frame_spans(run_id: str, instance: str, boots: list[str], events: list[dict], status: str) -> list[dict]:
    """Written once the run is over, when start and end times are known: the instance's root
    span, one span per worker boot that worked on it, then every recorded span of the instance
    again (a worker killed with SIGKILL cannot send what it had queued; trace.jsonl has it all).
    A killed boot's span ends at its kill; the last one at its last span."""
    spans = [s for s in read(run_id) if run_instance(s["instance"]) == instance]   # with its child workflows
    if not spans:
        return []
    t0 = min(s["ts"] - (s.get("ms") or 0) / 1000 for s in spans)
    t1 = max(s["ts"] for s in spans)
    kills = sorted(e["ts"] for e in events if e["what"] == "crash")
    root = _sid(instance, "root")
    out = [{"traceId": trace_id(instance), "spanId": root, "name": f"purchase_run {instance}", "kind": 1,
            "startTimeUnixNano": str(int(t0 * 1e9)), "endTimeUnixNano": str(int(t1 * 1e9)),
            "attributes": [{"key": k, "value": _val(v)} for k, v in {
                "session.id": instance, "dapr.workflow.instance_id": instance, "look_again.run": run_id,
                "look_again.boots": len(boots), "look_again.result": status,
                "look_again.crashes": sum(1 for k in kills if t0 <= k <= t1)}.items()],
            "status": {"code": 1 if status == "COMPLETED" else 2}}]
    for i, b in enumerate(boots):
        mine = [s for s in spans if s["boot"] == b]
        if not mine:
            continue
        bs = min(s["ts"] - (s.get("ms") or 0) / 1000 for s in mine)
        be = max(s["ts"] for s in mine)
        killed = i < len(boots) - 1
        if killed:
            be = next((k for k in kills if k >= be), be)
        out.append({"traceId": trace_id(instance), "spanId": _sid(instance, "boot", b), "parentSpanId": root,
                    "name": f"worker boot {i + 1} ({b})" + (" killed" if killed else ""), "kind": 1,
                    "startTimeUnixNano": str(int(bs * 1e9)), "endTimeUnixNano": str(int(be * 1e9)),
                    "attributes": [{"key": "look_again.boot", "value": _val(b)},
                                   {"key": "session.id", "value": _val(instance)},
                                   {"key": "look_again.spans", "value": _val(len(mine))}],
                    "status": {"code": 2, "message": "worker killed (SIGKILL)"} if killed else {"code": 1}})
    return out + [otlp_span(s) for s in spans]


def _body(spans: list[dict]) -> dict:
    return {"resourceSpans": [{"resource": {"attributes": [
        {"key": "service.name", "value": {"stringValue": SERVICE}},
        {"key": "service.version", "value": {"stringValue": "1"}}]},
        "scopeSpans": [{"scope": {"name": "lookagain.trace"}, "spans": spans}]}]}


def post(spans: list[dict]) -> bool:
    """Send spans now (used for the frame spans and by the background sender)."""
    return _post(spans) == len(spans) if _ENDPOINT and spans else False


def _post(spans: list[dict]) -> int:
    """How many of the spans were sent, in order; tracing never stops the workflow (the local
    file is the record), so a failure only stops this attempt."""
    import httpx
    headers = dict(h.split("=", 1) for h in _HEADERS.split(",") if "=" in h)
    sent = 0
    try:
        for i in range(0, len(spans), 200):
            r = httpx.post(_ENDPOINT, json=_body(spans[i:i + 200]), headers=headers, timeout=5)
            if 400 <= r.status_code < 500 and r.status_code not in (408, 429):
                _dropped[0] += min(200, len(spans) - i)   # the store refuses these spans for good: no retry
            else:
                r.raise_for_status()
            sent = min(len(spans), i + 200)
    except Exception:
        pass
    return sent


_dropped = [0]   # spans the trace store refused for good (the local trace file still has them)


KEEP_UNSENT = 50_000   # spans kept for another try while Nasiko's trace store is down or restarting


def _sender() -> None:
    wait = 0.5
    while True:
        with _cv:
            while not _queue:
                _cv.wait()
            batch = _queue[:]
            _queue.clear()
        sent = _post(batch)
        if sent < len(batch):   # the store is down: keep the rest, in order, and try again a little later
            with _cv:
                _queue[:0] = batch[sent:][-KEEP_UNSENT:]
            wait = min(wait * 2, 10.0)
        else:
            wait = 0.5
        time.sleep(wait)


if _ENDPOINT:
    threading.Thread(target=_sender, daemon=True, name="nasiko-otlp").start()


def _export(sp: dict) -> None:
    if not _ENDPOINT:
        return
    with _cv:
        _queue.append(otlp_span(sp))
        _cv.notify()


ACTIONS = {"match_lines": "pick offers (line matcher)", "read_ack": "read an acknowledgement (acknowledgement reader)",
           "ask_card": "write a card (card writer)"}


def token_use(run_id: str) -> dict:
    """The run's model tokens by action, from its own trace: calls, input and output tokens, the
    lines each action covered and the tokens per line, and the total against the run's budget."""
    by: dict[str, dict] = {}
    for t in read(run_id):
        if t["kind"] != "model":
            continue
        a = by.setdefault(t["name"], {"action": ACTIONS.get(t["name"], t["name"]), "calls": 0, "input": 0,
                                      "output": 0, "lines": 0, "stand_in": 0})
        a["calls"] += 1
        a["input"] += t.get("input_tokens") or 0
        a["output"] += t.get("output_tokens") or 0
        a["lines"] += len(t.get("lines") or []) or (1 if t.get("line") else 0)
        a["stand_in"] += 1 if t.get("fallback") else 0
    for a in by.values():
        a["total"] = a["input"] + a["output"]
        a["per_line"] = round(a["total"] / a["lines"]) if a["lines"] else None
    total = sum(a["total"] for a in by.values())
    from .safety import MAX_TOKENS_PER_RUN
    return {"by_action": by, "total": total, "budget": MAX_TOKENS_PER_RUN,
            "budget_used": round(total / MAX_TOKENS_PER_RUN, 3) if MAX_TOKENS_PER_RUN else None}
