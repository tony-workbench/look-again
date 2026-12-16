"""The purchase run as one Dapr Workflow (runs on Diagrid Catalyst or a local sidecar).

Modes (same code, one switch), compared on the scoreboard:
  scratch     (1) restart from scratch: a new run re-reads, re-approves, re-orders all 161
  plain       (2) plain resume: Dapr resumes, line 123 is simply sent again, lines 124-161
                  are ordered with the data read at approval time
  reapprove   (3) whole-PO re-approval: Dapr resumes; after a restart all 161 lines are
                  re-read and if any changed the whole PO goes back to the manager
  look_again  (4) ours: read each remaining line right before ordering and let Rulegate decide
                  every order against the purchasing rules (policy/purchasing.md): look the
                  interrupted line up before resending, and re-ask only the line that changed
"""
from __future__ import annotations

import json
import os
from collections.abc import Generator
from datetime import timedelta
from typing import Any

import dapr.ext.workflow as wf

from . import activities as A
from . import config, trace
from .decide import classify

rt = wf.WorkflowRuntime(maximum_concurrent_activity_work_items=32)
for fn in A.ALL:
    rt.register_activity(fn, name=fn.__name__)

_kept_seen: set = set()


def _note(ctx, inp: dict, step: str, res: dict, line: int | None = None) -> None:
    """When Dapr replays a step that finished under an earlier worker boot, it is kept
    progress: record it once ('replayed, not executed')."""
    if isinstance(res, dict) and res.get("boot") and res["boot"] != trace.BOOT and ctx.is_replaying:
        key = (ctx.instance_id, step, line, trace.BOOT)
        if key not in _kept_seen:
            _kept_seen.add(key)
            trace.emit(inp["run"], ctx.instance_id, "kept", step, line=line, from_boot=res["boot"])


def _wait(ctx, base: dict, event: str, remind_s: float, expire_s: float, escalate: str | None = None,
          line: int | None = None):
    """Wait for a person: a reminder after remind_s, then give up after expire_s (scaled) and mark
    the question expired. Returns the answer, or None when it expired. With escalate (the role
    asked), a question still open at ESCALATE_AFTER_S goes to that role's deputy first (rule 8):
    three durable timers, each surviving a crash, and one external event that any of them races."""
    ev = ctx.wait_for_external_event(event)
    t1 = ctx.create_timer(timedelta(seconds=config.human(remind_s)))
    done = yield wf.when_any([ev, t1])
    if done is ev:
        return ev.get_result()
    yield ctx.call_activity(A.ask_housekeeping, input={**base, "what": "remind", "event": event, "line": line})
    if escalate:
        te = ctx.create_timer(timedelta(seconds=config.human(config.ESCALATE_AFTER_S - remind_s)))
        done = yield wf.when_any([ev, te])
        if done is ev:
            return ev.get_result()
        deputy = A.rules.AUTHORITY["deputy"].get(escalate, escalate)
        yield ctx.call_activity(A.ask_housekeeping, input={**base, "what": "escalate", "event": event, "line": line,
                                                          "ask_id": f"{ctx.instance_id}:{event}", "to": deputy,
                                                          "from": escalate})
        remind_s = config.ESCALATE_AFTER_S
    t2 = ctx.create_timer(timedelta(seconds=config.human(expire_s - remind_s)))
    done = yield wf.when_any([ev, t2])
    if done is ev:
        return ev.get_result()
    yield ctx.call_activity(A.ask_housekeeping, input={**base, "what": "expire", "event": event,
                                                      "ask_id": f"{ctx.instance_id}:{event}"})
    return None


def _check_with_supplier(ctx, base: dict, n: int, dist: str, qty: int, price: float, check: bool, res: dict):
    """An order that got no answer and was not found: one card to the manager (ask the supplier), a
    reminder, the deputy, expiry, like every question. Then place_order again with the answer. A
    resend that gets no answer again asks again, up to three times."""
    for attempt in range(3):
        ev = f"unknown_{n}_{dist}_{attempt}"
        yield ctx.call_activity(A.unknown_card, input={**base, "line": n, "dist": dist, "qty": qty, "price": price,
                                                       "event": ev, "what": "order"})
        ans = yield from _wait(ctx, base, ev, config.REMIND_AFTER_S, config.EXPIRE_AFTER_S,
                               escalate="purchasing manager", line=n)
        if ans is None:
            return {**res, "how": "unknown_expired"}
        res = yield ctx.call_activity(A.place_order, input={**base, "line": n, "dist": dist, "qty": qty, "price": price,
                                                            "check": check, "after_check": ans["option"],
                                                            "confirmation": ev})
        if res["how"] != "unknown":
            break
    return res


@rt.workflow(name="confirm_order")
def confirm_order(ctx: wf.DaprWorkflowContext, inp: dict) -> Generator[Any, Any, dict]:
    """One line whose order may or may not have reached the supplier: only this line waits for the
    manager's answer; the rest of the PO goes on."""
    base = {k: inp.get(k) for k in ("run", "po", "world", "mode", "kills", "pauses", "guard")}
    base["instance"] = ctx.instance_id
    _read(ctx, base)
    _features(ctx, base)
    n = inp["line"]
    res = yield from _check_with_supplier(ctx, base, n, inp["dist"], inp["qty"], inp["price"], True, inp["res"])
    return {"line": n, "decision": "checked_with_supplier", "how": res["how"],
            "orders": [{"dist": inp["dist"], "qty": inp["qty"], "order_id": res.get("order_id"), "how": res["how"]}]}


def _not_approved(ctx, base: dict, mode: str, lines: list, total: float, event: str):
    """Nobody answered the approval before it ran out: nothing is ordered, the run ends."""
    yield ctx.call_activity(A.finish, input={**base, "summary": {"expired": event}})
    _status(ctx, phase="expired", ordered=0, total=len(lines), expired=event)
    return {"instance": ctx.instance_id, "mode": mode, "lines": len(lines), "total_approved": total,
            "resumed_at": None, "asked_lines": [], "held_lines": [], "reconcile": None, "results": {},
            "expired": event}


def _status(ctx, **kw) -> None:
    """The run's live status as JSON on the Dapr instance (Diagrid shows it; target.status reads it)."""
    ctx.set_custom_status(json.dumps(kw, default=str))


# Reads that change nothing may be retried by Dapr itself. Orders, approvals and anything that
# writes are never retried this way: place_order looks an unanswered order up first.
SAFE_READ = wf.RetryPolicy(first_retry_interval=timedelta(seconds=1), max_number_of_attempts=3,
                           backoff_coefficient=2.0, max_retry_interval=timedelta(seconds=8))


# LA_WORKFLOW_VERSION=1 runs the code from before the retry policy was added. A recorded run starts
# on it, is killed, and resumes on the current code: Dapr keeps that instance on the old path.
OLD_CODE = os.environ.get("LA_WORKFLOW_VERSION") == "1"
_versions_seen: set = set()


def _read(ctx, base: dict):
    """The retry policy for a read, only for instances started after it was added (Dapr versioning:
    ctx.is_patched is False for an instance whose history was recorded without it, so an instance
    that started before keeps replaying the steps it already recorded). The same goes for the
    crew's tasks (`crew-tasks`): a match batch per activity, and a card for an acknowledgement
    above its approval."""
    on = False if OLD_CODE else ctx.is_patched("retry-safe-reads")
    crew = False if OLD_CODE else ctx.is_patched("crew-tasks")
    key = (ctx.instance_id, trace.BOOT)
    if key not in _versions_seen:   # once per instance and worker boot: which path it took
        _versions_seen.add(key)
        trace.emit(base["run"], ctx.instance_id, "version", "retry-safe-reads", patched=on, crew_tasks=crew,
                   code="old" if OLD_CODE else "current", replaying=ctx.is_replaying)
    return (SAFE_READ if on else None), crew


def _features(ctx, base: dict) -> dict:
    """The workflow features added after the first recorded runs, each a Dapr workflow patch: an
    instance that started before one was added keeps replaying its old path, a new one takes it.
    Checked before the first step, like _read."""
    f = {name: (False if OLD_CODE else ctx.is_patched(name)) for name in ("escalation", "approval-package", "clear-to-build")}
    key = (ctx.instance_id, trace.BOOT, "features")
    if key not in _versions_seen:
        _versions_seen.add(key)
        trace.emit(base["run"], ctx.instance_id, "version", "features", **f, replaying=ctx.is_replaying)
    return f


@rt.workflow(name="purchase_run")
def purchase_run(ctx: wf.DaprWorkflowContext, inp: dict) -> Generator[Any, Any, dict]:
    mode = inp["mode"]
    base = {k: inp.get(k) for k in ("run", "po", "world", "mode", "kills", "pauses", "guard")}
    base["instance"] = ctx.instance_id
    check = mode in ("look_again", "reapprove")
    retry, crew = _read(ctx, base)   # before the first step (see ask_line)
    feats = _features(ctx, base)

    r = yield ctx.call_activity(A.expand_bom, input=base, retry_policy=retry)
    _note(ctx, inp, "expand_bom", r)
    lines = r["lines"]
    _status(ctx, phase="read", ordered=0, total=len(lines))

    reads = yield wf.when_all([ctx.call_activity(A.read_offer, input={**base, "line": l["line"], "purpose": "approval"},
                                                   retry_policy=retry)
                               for l in lines])
    for o in reads:
        _note(ctx, inp, "read_offer:approval", o, o["line"])
    offers = {o["line"]: o for o in reads}

    # The second approved supplier's offer too, for each line that has one (A: the offers compared).
    alts = {}
    if feats["approval-package"]:
        more = yield wf.when_all([ctx.call_activity(A.read_offer, input={**base, "line": l["line"], "purpose": "compare",
                                                                         "dist": "alt"}, retry_policy=retry)
                                  for l in lines if l.get("alt")])
        alts = {o["line"]: o for o in more}
    # Each line as the line matcher's question describes it: the part, the quantity and its offers.
    keys = ("dist", "unit_price", "stock", "lead_weeks", "packaging", "moq")
    drafted = [{"line": l["line"], "mpn": l["mpn"], "part": l.get("name") or l.get("description"), "qty": l["qty"],
                "offers": [{k: offers[l["line"]][k] for k in keys}]
                          + ([{k: alts[l["line"]][k] for k in keys}] if l["line"] in alts else [])}
               for l in lines]
    if crew:   # the line matcher's task, one activity per batch of 20
        parts = yield wf.when_all([ctx.call_activity(A.match_batch, input={**base, "batch": k, "lines": drafted[i:i + 20]})
                                   for k, i in enumerate(range(0, len(drafted), 20))])
        for k, part in enumerate(parts):
            _note(ctx, inp, f"match_batch:{k}", part)
        d = {"reasons": {r: w for part in parts for r, w in part["reasons"].items()}}
    else:
        d = yield ctx.call_activity(A.draft_po, input={**base, "lines": drafted})
        _note(ctx, inp, "draft_po", d)
    total = round(sum(l["qty"] * offers[l["line"]]["unit_price"] for l in lines), 2)

    pkg = None
    if feats["approval-package"]:   # A: what the manager approves on, built once and kept in the history
        pkg = yield ctx.call_activity(A.approval_package, input={**base, "lines": drafted, "reasons": d["reasons"]})
        _note(ctx, inp, "approval_package", pkg)
    # Level 1: the purchasing manager approves line by line (one receipt per line).
    _status(ctx, phase="approval", ordered=0, total=len(lines))
    rq = yield ctx.call_activity(A.request_approval, input={**base, "event": "po_approval", "kind": "po",
                                                            "lines": [l["line"] for l in lines],
                                                            "card": {"total": total, **({"package": pkg["hash"],
                                                                     "package_summary": pkg["summary"]} if pkg else {})}})
    _note(ctx, inp, "request_approval", rq)
    ans = yield from _wait(ctx, base, "po_approval", config.REMIND_AFTER_S, config.EXPIRE_AFTER_S,
                           escalate="purchasing manager" if feats["escalation"] else None)
    if ans is None:
        return (yield from _not_approved(ctx, base, mode, lines, total, "po_approval"))
    signed = [ans.get("by") or "purchasing manager"]
    receipts = {}
    for l in lines:
        o = offers[l["line"]]
        receipts[l["line"]] = {"line": l["line"], "unit_price": o["unit_price"], "qty": l["qty"], "ppv": l["ppv"],
                               "fingerprint": o["fingerprint"], "packaging": o["packaging"], "moq": o["moq"],
                               **({"package": pkg["hash"]} if pkg else {})}
    if not feats["escalation"]:
        rr = yield ctx.call_activity(A.record_receipts, input={**base, "receipts": list(receipts.values()),
                                                               "version": 1, "approver": "purchasing manager"})
        _note(ctx, inp, "record_receipts", rr)
    # Level 2: above the limit the operations director signs off too.
    if total > config.DIRECTOR_LIMIT:
        rq = yield ctx.call_activity(A.request_approval, input={**base, "event": "director_approval", "kind": "director",
                                                                "lines": [], "level": "director",
                                                                "card": {"total": total}})
        _note(ctx, inp, "request_director", rq)
        ans = yield from _wait(ctx, base, "director_approval", config.REMIND_AFTER_S, config.EXPIRE_AFTER_S,
                               escalate="operations director" if feats["escalation"] else None)
        if ans is None:
            return (yield from _not_approved(ctx, base, mode, lines, total, "director_approval"))
        signed.append(ans.get("by") or "operations director")
    if feats["escalation"]:   # recorded once every signature it needs is in (rule 8)
        rr = yield ctx.call_activity(A.record_receipts, input={**base, "receipts": list(receipts.values()),
                                                               "version": 1, "approver": " and ".join(signed),
                                                               "approvers": signed, "po_total": total})
        _note(ctx, inp, "record_receipts", rr)

    # Ordering, line by line.
    pending, held, asked, results = [], [], [], {}
    prev_boot, resumed_at, reapproved = r["boot"], None, False
    for i, l in enumerate(lines):
        n = l["line"]
        rc = receipts[n]
        _status(ctx, phase="order", ordered=i, total=len(lines), line=n, resumed_at=resumed_at,
                asked=len(asked), held=len(held), waiting=len(pending),
                refused=sum(1 for v in results.values() if v.get("cls") == "refused"))

        if mode == "reapprove" and resumed_at is not None and not reapproved:
            reapproved = True
            fresh = yield wf.when_all([ctx.call_activity(A.read_offer, input={**base, "line": x["line"], "purpose": "reapprove"},
                                                               retry_policy=retry)
                                       for x in lines])
            fresh_by = {o["line"]: o for o in fresh}
            changed = [x["line"] for x in lines[i:] if classify(receipts[x["line"]], fresh_by[x["line"]], x["qty"]) == "changed"]
            if changed:
                rq = yield ctx.call_activity(A.request_approval, input={
                    **base, "event": "po_reapproval", "kind": "reapprove", "lines": [x["line"] for x in lines],
                    "card": {"changed": changed, "now": {str(c): fresh_by[c] for c in changed},
                             "approved": {str(c): receipts[c] for c in changed}}})
                ans = yield from _wait(ctx, base, "po_reapproval", config.REMIND_AFTER_S, config.EXPIRE_AFTER_S)
                if ans is None:   # the re-approval ran out: nothing more is ordered
                    return (yield from _not_approved(ctx, base, mode, lines, total, "po_reapproval"))
                asked += [x["line"] for x in lines]
                held = [x["line"] for x in lines[i:] if x["line"] not in changed]
                new = []
                for x in lines:
                    o = fresh_by[x["line"]]
                    rcx = {**receipts[x["line"]], "unit_price": o["unit_price"], "fingerprint": o["fingerprint"],
                           "packaging": o["packaging"], "moq": o["moq"]}
                    dec = (ans or {}).get("decisions", {}).get(str(x["line"]))
                    if dec:
                        rcx["decision"] = dec["id"]
                        rcx["decision_orders"] = dec["orders"]
                        rcx["decision_dists"] = [o["dist"] for o in dec["orders"]]
                        rcx["approved_total"] = round(sum(o["qty"] * o["unit_price"] for o in dec["orders"]), 6)
                    receipts[x["line"]] = rcx
                    new.append(dict(rcx))
                yield ctx.call_activity(A.record_receipts, input={**base, "receipts": new, "version": 2,
                                                                  "approver": "purchasing manager (whole PO)"})
            rc = receipts[n]

        if mode == "plain":
            res = yield ctx.call_activity(A.place_order, input={**base, "line": n, "qty": rc["qty"],
                                                                "price": rc["unit_price"], "check": False})
        else:
            off = yield ctx.call_activity(A.read_offer, input={**base, "line": n, "purpose": "pre_order", "receipt": rc})
            _note(ctx, inp, "read_offer:pre_order", off, n)
            if off["boot"] != prev_boot and resumed_at is None and i > 0:
                resumed_at = n
            prev_boot = off["boot"]
            cls = classify(rc, off, rc["qty"])
            gate = off.get("gate")   # Look Again: Rulegate's answer; the other ways use the rule in decide.py
            if gate:
                cls = "refused" if gate["decision"] == "block" else "changed" if gate["decision"] == "do_first" else \
                    "within_ppv" if gate["guides"] else "unchanged" if cls == "changed" else cls
            if cls == "refused":   # outside the approval: never sent
                results[n] = {"cls": "refused", "why": gate["rules"]}
                continue
            if rc.get("decision_orders") is not None:  # decided in the whole-PO re-approval
                for k, o in enumerate(rc["decision_orders"]):
                    res = yield ctx.call_activity(A.place_order, input={**base, "line": n, "dist": o["dist"], "qty": o["qty"],
                                                                        "price": o["unit_price"], "check": check})
                results[n] = {"cls": "decided", "how": "whole_po"}
                continue
            if cls == "changed":
                asked.append(n)
                pending.append(ctx.call_child_workflow(ask_line, input={**base, "line": n, "receipt": rc, "offer": off,
                                                                        "attempt": 1, "gate": gate},
                                                       instance_id=f"{ctx.instance_id}-L{n:03d}"))
                results[n] = {"cls": "asked"}
                continue
            res = yield ctx.call_activity(A.place_order, input={**base, "line": n, "qty": rc["qty"],
                                                                "price": off["unit_price"], "check": check})
            if res["how"] in ("expired", "reask"):   # Rulegate: the approval no longer covers it, ask the manager again
                asked.append(n)
                pending.append(ctx.call_child_workflow(ask_line, input={**base, "line": n, "receipt": rc, "offer": off,
                                                                        "attempt": 1, "why": res["how"]},
                                                       instance_id=f"{ctx.instance_id}-L{n:03d}"))
                results[n] = {"cls": "asked", "why": res["why"]}
                continue
            if res["how"] == "refused":   # outside every approval: never sent
                results[n] = {"cls": "refused", "why": res["why"]}
                continue
            if res["how"] == "unknown":   # sent, no answer, not found: the manager checks; only this line waits
                asked.append(n)
                pending.append(ctx.call_child_workflow(confirm_order, input={**base, "line": n, "dist": res["dist"], "qty": rc["qty"],
                                                                             "price": off["unit_price"], "res": res},
                                                       instance_id=f"{ctx.instance_id}-U{n:03d}"))
                results[n] = {"cls": "unknown"}
                continue
            results[n] = {"cls": cls}
        _note(ctx, inp, "place_order", res, n)
        if res["boot"] != prev_boot and resumed_at is None and i > 0:
            resumed_at = n
        prev_boot = res["boot"]
        results.setdefault(n, {})["how"] = res["how"]

    _status(ctx, phase="waiting_on_people" if pending else "reconcile", ordered=len(lines), total=len(lines),
            resumed_at=resumed_at, waiting=len(pending))
    decisions = (yield wf.when_all(pending)) if pending else []
    for dres in decisions:
        results[dres["line"]] = {**results.get(dres["line"], {}), **dres}
    rec = yield ctx.call_activity(A.reconcile, input=base)
    _note(ctx, inp, "reconcile", rec)
    above = [f for f in rec["flags"] if f.get("why") == "above the approval" and f["line"] in receipts] if crew and inp["guard"] else []
    for f in above:   # the acknowledgement reader hands the line to the card writer: one card, one answer
        c = yield ctx.call_activity(A.ack_card, input={**base, "line": f["line"], "receipt": receipts[f["line"]], "ack": f["ack"]})
        _note(ctx, inp, "ack_card", c, f["line"])
        _status(ctx, phase="waiting_on_people", ordered=len(lines), total=len(lines), resumed_at=resumed_at, waiting=1)
        got = yield from _wait(ctx, base, c["event"], config.REMIND_AFTER_S, config.EXPIRE_AFTER_S)
        results.setdefault(f["line"], {})["ack_review"] = (got or {}).get("option", "expired")
    build = None
    if feats["clear-to-build"] and mode == "look_again":   # B: follow the deliveries until the build can start
        _status(ctx, phase="tracking", ordered=len(lines), total=len(lines), resumed_at=resumed_at)
        build = yield ctx.call_child_workflow(clear_to_build, input={**base, "week": 0, "replans": {}},
                                              instance_id=f"{ctx.instance_id}-ctb")
    summary = {"instance": ctx.instance_id, "mode": mode, "lines": len(lines), "total_approved": total,
               "resumed_at": resumed_at, "asked_lines": asked, "held_lines": held, "reconcile": rec,
               "results": {str(k): v for k, v in results.items()},
               **({"package": pkg["hash"]} if pkg else {}), **({"build": build} if build else {})}
    yield ctx.call_activity(A.finish, input={**base, "summary": {k: summary[k] for k in ("resumed_at", "asked_lines")}})
    _status(ctx, phase="done", ordered=len(lines), total=len(lines), resumed_at=resumed_at)
    return summary


@rt.workflow(name="ask_line")
def ask_line(ctx: wf.DaprWorkflowContext, inp: dict) -> Generator[Any, Any, dict]:
    """One changed line: write the card, wait for the manager (reminder, expiry), re-read
    once after the answer, then place exactly what was chosen."""
    base = {k: inp.get(k) for k in ("run", "po", "world", "mode", "kills", "pauses", "guard")}
    base["instance"] = ctx.instance_id
    n, rc, off = inp["line"], inp["receipt"], inp["offer"]
    # Checked before the first step: a patch first checked after a pause/resume makes Dapr's replay
    # disagree with the history ("Patch mismatch") and the instance stalls (found by a break_it case).
    retry, _ = _read(ctx, base)
    feats = _features(ctx, base)
    c = yield ctx.call_activity(A.write_card, input={**base, "line": n, "receipt": rc, "offer": off, "why": inp.get("why"),
                                                     "gate": inp.get("gate")})
    _note(ctx, inp, "write_card", c, n)
    if feats["escalation"]:
        ans = yield from _wait(ctx, base, "decision", config.REMIND_AFTER_S, config.EXPIRE_AFTER_S,
                               escalate="purchasing manager", line=n)
        if ans is None:
            return {"line": n, "decision": "expired", "orders": []}
    else:
        ev = ctx.wait_for_external_event("decision")
        t1 = ctx.create_timer(timedelta(seconds=config.human(config.REMIND_AFTER_S)))
        done = yield wf.when_any([ev, t1])
        if done is not ev:
            yield ctx.call_activity(A.ask_housekeeping, input={**base, "what": "remind", "line": n})
            t2 = ctx.create_timer(timedelta(seconds=config.human(config.EXPIRE_AFTER_S - config.REMIND_AFTER_S)))
            done = yield wf.when_any([ev, t2])
            if done is not ev:
                yield ctx.call_activity(A.ask_housekeeping, input={**base, "what": "expire", "line": n,
                                                                  "ask_id": f"{ctx.instance_id}:decision"})
                return {"line": n, "decision": "expired", "orders": []}
        ans = ev.get_result()
    choice = next(o for o in c["card"]["options_full"] if o["id"] == ans["option"])
    signed = [ans.get("by") or "purchasing manager"]
    if feats["escalation"] and choice["orders"] and choice["extra_usd"] > config.LINE_DIRECTOR_LIMIT:
        # Rule 8: an answer that costs this much more needs the operations director's signature too.
        yield ctx.call_activity(A.request_approval, input={**base, "event": "director_line", "kind": "director",
                                                           "lines": [n], "level": "director",
                                                           "card": {"line": n, "choice": choice["text"],
                                                                    "extra_usd": choice["extra_usd"],
                                                                    "answered_by": signed[0]}})
        co = yield from _wait(ctx, base, "director_line", config.REMIND_AFTER_S, config.EXPIRE_AFTER_S,
                              escalate="operations director", line=n)
        if not (co or {}).get("approve"):
            return {"line": n, "decision": "not countersigned" if co else "expired", "orders": []}
        signed.append(co.get("by") or "operations director")
    if choice["orders"] and inp["attempt"] < 3:
        again = yield ctx.call_activity(A.read_offer, input={**base, "line": n, "purpose": "after_decision"},
                                        retry_policy=retry)
        if again["fingerprint"] != off["fingerprint"]:
            return (yield ctx.call_child_workflow(ask_line, input={**inp, "offer": again, "attempt": inp["attempt"] + 1},
                                                  instance_id=f"{ctx.instance_id}-a{inp['attempt'] + 1}"))
    check = inp["mode"] in ("look_again", "reapprove")
    # The answer is recorded first: it is the approval the orders below are checked against.
    yield ctx.call_activity(A.record_receipts, input={**base, "version": inp["attempt"] + 1, "approver": "purchasing manager (line)",
                                                      **({"approvers": signed} if feats["escalation"] else {}),
                                                      "receipts": [{**rc, "decision": choice["id"],
                                                                    "extra_usd": choice["extra_usd"],
                                                                    "decision_orders": choice["orders"],
                                                                    "decision_dists": [o["dist"] for o in choice["orders"]],
                                                                    "backorder_ok": bool(choice.get("backorder_ok")),
                                                                    "approved_total": round(sum(o["qty"] * o["unit_price"] for o in choice["orders"]), 6)}]})
    placed = []
    for o in choice["orders"]:
        res = yield ctx.call_activity(A.place_order, input={**base, "line": n, "dist": o["dist"], "qty": o["qty"],
                                                            "price": o["unit_price"], "check": check})
        if res["how"] == "unknown":   # this line is already its own workflow: wait for the manager here
            res = yield from _check_with_supplier(ctx, base, n, o["dist"], o["qty"], o["unit_price"], check, res)
        if res["how"] in ("expired", "reask") and inp["attempt"] < 3:   # Rulegate: no longer covered, ask again
            return (yield ctx.call_child_workflow(ask_line, input={**inp, "attempt": inp["attempt"] + 1, "why": res["how"]},
                                                  instance_id=f"{ctx.instance_id}-a{inp['attempt'] + 1}"))
        placed.append({**o, "order_id": res["order_id"], "how": res["how"],   # already confirmed: what it was for
                       **({"qty": res["qty"]} if res.get("qty") is not None else {})})
    if any(p["how"] in ("refused", "expired", "reask") for p in placed):   # never sent; reported, not counted as ordered
        return {"line": n, "decision": "refused", "orders": [p for p in placed if p["how"] not in ("refused", "expired", "reask")],
                "refused": [p for p in placed if p["how"] in ("refused", "expired", "reask")], "extra_usd": choice["extra_usd"]}
    return {"line": n, "decision": choice["id"], "orders": placed, "extra_usd": choice["extra_usd"]}


@rt.workflow(name="clear_to_build")
def clear_to_build(ctx: wf.DaprWorkflowContext, inp: dict) -> Generator[Any, Any, dict]:
    """B: once a week (a durable timer), look at every delivery of the PO. A part that will arrive
    after production starts goes to the manager as its own child workflow (rule 9). When nothing
    is still to come, the build is clear to start. Each week ends with continue-as-new, so the
    instance's history stays one week long however many weeks the parts take."""
    base = {k: inp.get(k) for k in ("run", "po", "world", "mode", "kills", "pauses", "guard")}
    base["instance"] = ctx.instance_id
    retry, _ = _read(ctx, base)
    _features(ctx, base)
    st = yield ctx.call_activity(A.delivery_status, input={**base, "week": inp["week"]}, retry_policy=retry)
    _note(ctx, inp, "delivery_status", st)
    replans = dict(inp["replans"])
    new = [n for n in st["late"] if str(n) not in replans]
    _status(ctx, phase="tracking", week=inp["week"], week_now=st["week_now"], start_week=st["start_week"],
            late=st["late"], bikes_buildable=st["bikes_buildable"], replans=len(replans) + len(new))
    if new:   # each late part is its own question, asked at the same time
        got = yield wf.when_all([ctx.call_child_workflow(replan_line, input={**base, "status": st["lines"][str(n)],
                                                                             "start_week": st["start_week"]},
                                                         instance_id=f"{ctx.instance_id}-R{n:03d}") for n in new])
        for g in got:
            replans[str(g["line"])] = g
    if st["done"] or inp["week"] >= config.MAX_TRACK_WEEKS:
        starts = [g.get("start_week") for g in replans.values() if g.get("start_week")]
        out = {"clear_to_build": st["done"], "week_now": st["week_now"], "weeks_checked": inp["week"] + 1,
               "parts_in_by_week": st["parts_in_by_week"],
               # production starts when the last part is in, if that is later than planned
               "start_week_planned": st["start_week"],
               "start_week": max([st["start_week"]] + starts + [st["parts_in_by_week"]]),
               "bikes_buildable": st["bikes_buildable"], "missing": st["missing"], "replans": replans}
        _status(ctx, phase="clear_to_build" if st["done"] else "gave_up", **{k: out[k] for k in ("week_now", "start_week", "bikes_buildable")})
        return out
    yield ctx.create_timer(timedelta(seconds=config.WEEK_S))
    ctx.continue_as_new({**inp, "week": inp["week"] + 1, "replans": replans})


@rt.workflow(name="replan_line")
def replan_line(ctx: wf.DaprWorkflowContext, inp: dict) -> Generator[Any, Any, dict]:
    """One late part (rule 9): the card writer's card, the manager's answer (reminder, deputy, expiry),
    the director too above USD 2,000 (rule 8), then the expedite, looked up before it is paid."""
    base = {k: inp.get(k) for k in ("run", "po", "world", "mode", "kills", "pauses", "guard")}
    base["instance"] = ctx.instance_id
    retry, _ = _read(ctx, base)
    _features(ctx, base)
    x = inp["status"]
    n = x["line"]
    c = yield ctx.call_activity(A.replan_card, input={**base, "status": x, "start_week": inp["start_week"]})
    _note(ctx, inp, "replan_card", c, n)
    ans = yield from _wait(ctx, base, "replan", config.REMIND_AFTER_S, config.EXPIRE_AFTER_S,
                           escalate="purchasing manager", line=n)
    if ans is None:
        return {"line": n, "decision": "expired"}
    choice = next(o for o in c["card"]["options_full"] if o["id"] == ans["option"])
    signed = [ans.get("by") or "purchasing manager"]
    if choice["extra_usd"] > config.LINE_DIRECTOR_LIMIT:
        yield ctx.call_activity(A.request_approval, input={**base, "event": "director_line", "kind": "director",
                                                           "lines": [n], "level": "director",
                                                           "card": {"line": n, "choice": choice["text"],
                                                                    "extra_usd": choice["extra_usd"], "answered_by": signed[0]}})
        co = yield from _wait(ctx, base, "director_line", config.REMIND_AFTER_S, config.EXPIRE_AFTER_S,
                              escalate="operations director", line=n)
        if not (co or {}).get("approve"):
            return {"line": n, "decision": "not countersigned" if co else "expired"}
        signed.append(co.get("by") or "operations director")
    rr = yield ctx.call_activity(A.record_replan, input={**base, "line": n, "choice": choice, "approvers": signed})
    out = {"line": n, "decision": choice["id"], "approvers": signed, "extra_usd": choice["extra_usd"]}
    if choice["id"] == "start_later":
        out["start_week"] = choice["start_week"]
    elif rr["authority"] == "ok":
        e = yield ctx.call_activity(A.expedite_order, input={**base, "line": n, "orders": x["orders"],
                                                             "fee_per_unit": choice["fee_per_unit"]})
        said: dict = {}
        for attempt in range(3):   # an expedite with no answer, not found: the manager checks with the supplier
            unknown = [o for o in e["orders"] if o["how"] == "unknown"]
            if not unknown:
                break
            for o in unknown:
                ev = f"unknown_exp_{o['order_id']}_{attempt}"
                yield ctx.call_activity(A.unknown_card, input={**base, "line": n, "event": ev, "what": "expedite"})
                got = yield from _wait(ctx, base, ev, config.REMIND_AFTER_S, config.EXPIRE_AFTER_S,
                                       escalate="purchasing manager", line=n)
                said[str(o["order_id"])] = (got or {}).get("option", "expired")   # no answer: nothing more is paid
            e = yield ctx.call_activity(A.expedite_order, input={**base, "line": n, "orders": x["orders"],
                                                                 "fee_per_unit": choice["fee_per_unit"], "after_check": said})
        _note(ctx, inp, "expedite_order", e, n)
        out["expedite"] = e["orders"]
    return out


def main() -> None:
    import signal
    import threading
    from . import graph
    graph.setup()
    rt.start()
    trace.emit("_worker", "-", "boot", "worker_start")
    print("worker up, boot", trace.BOOT, flush=True)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *a: stop.set())
    stop.wait()
    rt.shutdown()


if __name__ == "__main__":
    main()
