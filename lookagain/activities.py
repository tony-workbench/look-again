"""Activities: the only code that touches the outside world (distributor, Relate, model).
Each one writes trace spans. Dapr records their results, so after a restart a
finished activity is replayed from history and never runs again."""
from __future__ import annotations

import json
import os
import re
import signal
import time

import httpx

from . import config, graph, model, rules, safety, trace
from .bom import BY_LINE, BOM

BOOT = trace.BOOT
_http = None


def http() -> httpx.Client:
    global _http
    if _http is None:
        _http = httpx.Client(base_url=config.DIST_URL, timeout=config.scaled(config.CLIENT_TIMEOUT_S))
    return _http


def _ctxinfo(inp: dict) -> tuple[str, str]:
    rdir, inst = config.RUNS / inp["run"], inp["instance"]
    # 'Restart from scratch' throws the old run away: the harness marks its instance
    # abandoned before the worker comes back, so leftover steps of it do nothing.
    if (rdir / f"abandoned-{inst}").exists():
        raise RuntimeError("instance abandoned by a restart from scratch")
    # Every worker under the app ID can be handed any open instance of that app. An instance
    # left open by an earlier, stopped attempt of the same run would otherwise act on this
    # attempt's PO, so only the instances (and their child workflows) this attempt started may act.
    live = [p.name[5:] for p in rdir.glob("live-*")]
    if not any(inst == x or inst.startswith(x + "-") for x in live):
        raise RuntimeError(f"instance {inst} is not part of the current attempt of {inp['run']}")
    return inp["run"], inst


def _kill_point(inp: dict, point: str) -> None:
    """Hard crash (SIGKILL, no cleanup) at a planned point, once per run.
    In a baseline run the same point is a pause instead: the harness applies the
    same simulated world changes, then lets the run continue."""
    armed = config.RUNS / inp["run"] / "kill-next-send"   # live demo: "pull the plug" button
    if point.startswith("after_send:") and armed.exists():
        armed.unlink(missing_ok=True)
        run_id, inst = _ctxinfo(inp)
        trace.emit(run_id, inst, "crash", point, status="killed")
        os.kill(os.getpid(), signal.SIGKILL)
    if point not in inp.get("kills", []) and point not in inp.get("pauses", []):
        return
    marker = config.RUNS / inp["run"] / f"point-{point.replace(':', '-')}.done"
    if marker.exists():
        return
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(str(time.time()))
    run_id, inst = _ctxinfo(inp)
    if point in inp.get("kills", []):
        trace.emit(run_id, inst, "crash", point, status="killed")
        os.kill(os.getpid(), signal.SIGKILL)
    trace.emit(run_id, inst, "pause", point)
    go = config.RUNS / inp["run"] / "resume.ok"
    while not go.exists():
        time.sleep(0.05)


def _retry_after(r: httpx.Response) -> float:
    """Retry-After in seconds; 0 when missing or given as an HTTP date."""
    try:
        return max(float(r.headers.get("Retry-After", "0") or 0), 0.0)
    except ValueError:
        return 0.0


def _call(inp: dict, method: str, url: str, *, line: int | None, name: str, retry_timeouts: bool = True,
          **kw) -> httpx.Response:
    """Distributor call with 429 back-off and timeout retries, each visible in the trace.
    retry_timeouts=False re-raises the first timeout: a timed-out order may still land."""
    run_id, inst = _ctxinfo(inp)
    headers = {"X-World": inp["world"]}
    timeouts = unavailable = 0
    while True:
        t = time.time()
        try:
            r = http().request(method, url, headers=headers, **kw)
        except httpx.TimeoutException:
            timeouts += 1
            trace.emit(run_id, inst, "tool", name, line=line, ms=(time.time() - t) * 1000,
                       status="timeout", reason="TIMEOUT")
            if not retry_timeouts or timeouts > config.TIMEOUT_RETRIES:
                if inp.get("guard") and retry_timeouts:
                    safety.supplier_call(False, run_id, inst, name, line)
                raise
            time.sleep(config.scaled(0.5) * 2 ** timeouts)
            continue
        if r.status_code in (502, 504) and not retry_timeouts:
            # A gateway error on an order: the supplier may have taken it before the gateway
            # gave up. Same as a timeout: never resend blind, the caller looks it up first.
            trace.emit(run_id, inst, "tool", name, line=line, ms=(time.time() - t) * 1000,
                       status=str(r.status_code), reason="TIMEOUT")
            raise httpx.TimeoutException(f"gateway {r.status_code}: the request may have landed", request=r.request)
        if r.status_code in (502, 503, 504):
            # 503: the supplier says it took nothing, so trying again is safe (502/504 too, for
            # reads). If this worker dies meanwhile, the half-written record still forces a lookup.
            unavailable += 1
            wait = min(_retry_after(r) or config.scaled(0.5) * 2 ** unavailable, config.scaled(30))
            trace.emit(run_id, inst, "tool", name, line=line, ms=(time.time() - t) * 1000,
                       status=str(r.status_code))
            if unavailable > config.UNAVAILABLE_RETRIES:
                if inp.get("guard"):
                    safety.supplier_call(False, run_id, inst, name, line)
                r.raise_for_status()
            time.sleep(wait)
            trace.emit(run_id, inst, "retry", name, line=line, reason="UNAVAILABLE", waited=round(wait, 3))
            continue
        if r.status_code == 429:
            wait = _retry_after(r) or 1.0
            trace.emit(run_id, inst, "tool", name, line=line, ms=(time.time() - t) * 1000,
                       status="429", retry_after=wait)
            time.sleep(wait)
            trace.emit(run_id, inst, "retry", name, line=line, reason="RATE_LIMIT", waited=wait)
            continue
        trace.emit(run_id, inst, "tool", name, line=line, ms=(time.time() - t) * 1000,
                   status=str(r.status_code))
        if inp.get("guard"):
            safety.supplier_call(r.is_success, run_id, inst, name, line)
        r.raise_for_status()
        return r


def expand_bom(ctx, inp: dict) -> dict:
    run_id, inst = _ctxinfo(inp)
    lines = [b.to_dict() for b in BOM]
    with trace.span(run_id, inst, "relate", "save_bom"):
        graph.save_bom(inp["po"], run_id, inp["mode"], lines)
    with trace.span(run_id, inst, "relate", "quantities"):
        q = graph.quantities(inp["po"])  # BOM qty per bike x batch, computed in Cypher
    for l in q:   # what the line matcher and the approval package need beside the quantity
        b = BY_LINE[l["line"]]
        l.update(name=b.name, description=b.description, alt=b.alt)
    return {"lines": q, "boot": BOOT}


def read_offer(ctx, inp: dict) -> dict:
    run_id, inst = _ctxinfo(inp)
    line, purpose = inp["line"], inp["purpose"]
    reason = {"pre_order": "PRE_ORDER_READ", "after_decision": "CHANGED_LINE",
              "reapprove": None}.get(purpose)
    _kill_point(inp, f"read:{line}")
    t = time.time()
    r = _call(inp, "GET", f"/products/{BY_LINE[line].mpn}", params={"dist": inp.get("dist", "dk"), "line": line},
              line=line, name=f"read_offer:{purpose}")
    offer = r.json()
    trace.emit(run_id, inst, "step", f"read_offer:{purpose}", line=line, reason=reason,
               ms=(time.time() - t) * 1000,   # what was read is recorded, so the replay check can decide again
               offer={k: offer.get(k) for k in ("dist", "unit_price", "stock", "lead_weeks", "packaging", "moq", "status", "fingerprint")})
    seq = time.time_ns() // 1000   # microseconds: orders the reads of one line at one supplier
    with trace.span(run_id, inst, "relate", "save_offer", line=line):
        graph.save_offer(inp["po"], line, offer["dist"], offer, purpose, seq)
    out = {k: offer[k] for k in ("unit_price", "stock", "lead_weeks", "packaging", "moq", "fingerprint", "status", "dist")}
    out.update(line=line, boot=BOOT, seq=seq)
    if inp.get("guard") and purpose == "pre_order":
        # What moved since the approval goes into Rulegate's history; Rulegate then says whether the
        # approval still covers ordering this line now (policy/purchasing.md).
        out["gate"] = rules.before_ordering(rules.db_for(run_id), inp["receipt"], offer, run_id, inst, line)
        _decided(run_id, inst, inp["po"], line, offer["dist"], out["gate"])
    return out


def match_batch(ctx, inp: dict) -> dict:
    """The line matcher's task for one batch of up to 20 lines: one Dapr activity each, so a batch
    that finished is kept in the workflow history and never asked again, and a kill redoes only
    the batch it cut off."""
    run_id, inst = _ctxinfo(inp)
    _kill_point(inp, f"model:match:{inp['batch']}")
    if inp.get("guard"):
        safety.before_model(run_id, inst, "match_lines")
    t = time.time()
    with trace.for_instance(inst, inp.get("po")):
        ans, usage = model.match_lines(inp["lines"])
    trace.emit(run_id, inst, "model", "match_lines", ms=(time.time() - t) * 1000, batch=inp["batch"],
               lines=[l["line"] for l in inp["lines"]], **usage)
    return {"reasons": {a["line"]: a.get("why", "") for a in ans.get("lines", [])}, "boot": BOOT}


def ack_card(ctx, inp: dict) -> dict:
    """The handoff from the acknowledgement reader to the card writer: a supplier confirmed a line
    above its approved price, and the manager gets one card for it (the order stands; dispute the
    price, or accept it). The ask has a fixed id, so a card written again after a kill is the same card."""
    run_id, inst = _ctxinfo(inp)
    line, rc, ack = inp["line"], inp["receipt"], inp["ack"]
    _kill_point(inp, f"handoff:{line}")
    qty = rc["qty"]
    extra = round((ack - rc["unit_price"]) * qty, 2)
    options = [{"id": "dispute", "orders": [], "extra_usd": 0.0,
                "text": f"Ask the supplier to bill the approved USD {rc['unit_price']} (the order stands)."},
               {"id": "accept", "orders": [], "extra_usd": extra,
                "text": f"Accept USD {ack} for these {qty} pieces: USD {extra} over approval."}]
    off = {"unit_price": ack, "stock": qty, "confirmed_by": "supplier acknowledgement"}   # every piece confirmed
    if inp.get("guard"):
        safety.before_model(run_id, inst, "ask_card")
    t = time.time()
    with trace.for_instance(inst, inp.get("po")):
        card, usage = model.ask_card({"line": line, "mpn": BY_LINE[line].mpn, "qty": qty,
                                      "why": "the supplier confirmed a price above the approval"}, rc, off, options)
    trace.emit(run_id, inst, "model", "ask_card", line=line, reason="ACK_ABOVE_APPROVAL",
               ms=(time.time() - t) * 1000, **usage)
    card |= {"options_full": options, "approved": {"unit_price": rc["unit_price"], "qty": qty, "ppv": rc["ppv"]}, "now": off}
    ev = f"ack_review_{line}"
    with trace.span(run_id, inst, "relate", "ask_create", ask=ev, line=line):
        graph.ask_create(f"{inst}:{ev}", inst, ev, inp["po"], [line], "ack", card, "manager")
    return {"line": line, "event": ev, "boot": BOOT}


def draft_po(ctx, inp: dict) -> dict:
    """Model call 1 on the workflow code from before match_batch (an instance started on it replays
    it): match lines to offers with one-line reasons, in batches of 20 sent at once."""
    from concurrent.futures import ThreadPoolExecutor
    run_id, inst = _ctxinfo(inp)
    lines = inp["lines"]
    batches = [lines[i:i + 20] for i in range(0, len(lines), 20)]

    def one(batch: list[dict]) -> dict:
        if inp.get("guard"):
            safety.before_model(run_id, inst, "match_lines")
        t = time.time()
        with trace.for_instance(inst, inp.get("po")):   # a call through Nasiko names this instance's trace
            ans, usage = model.match_lines(batch)
        trace.emit(run_id, inst, "model", "match_lines", ms=(time.time() - t) * 1000,
                   lines=[l["line"] for l in batch], **usage)
        return ans

    reasons = {}
    with ThreadPoolExecutor(max_workers=config.MODEL_PARALLEL) as pool:
        for ans in pool.map(one, batches):
            for a in ans.get("lines", []):
                reasons[a["line"]] = a.get("why", "")
    return {"reasons": reasons, "boot": BOOT}


def request_approval(ctx, inp: dict) -> dict:
    run_id, inst = _ctxinfo(inp)
    card = inp.get("card", {})
    with trace.span(run_id, inst, "relate", "ask_create", ask=inp["event"], lines_n=len(inp["lines"])):
        graph.ask_create(f"{inst}:{inp['event']}", inst, inp["event"], inp["po"], inp["lines"], inp["kind"],
                         card, inp.get("level", "manager"))
    return {"boot": BOOT}


def record_receipts(ctx, inp: dict) -> dict:
    """Each receipt is a scoped approval: which supplier, how many pieces, at most what unit
    price, and until when (safety.GRANT_TTL_S, scaled like the manager's timers)."""
    run_id, inst = _ctxinfo(inp)
    until = time.time() + config.human(safety.GRANT_TTL_S)
    approvers = inp.get("approvers")   # who signed (rule 8); None on the code from before it
    if inp.get("guard"):   # the approval goes into Rulegate's history: the PO's covers every line, an answer its line
        db = rules.db_for(run_id)
        if inp["version"] == 1:
            rules.note(db, "approve", rules.target(), f"{inp['approver']} approved the PO", run_id, inst)
        else:
            for r in inp["receipts"]:
                rules.note(db, "approve", rules.target(r["line"]), f"{inp['approver']}: {r.get('decision')}", run_id, inst, r["line"])
    for r in inp["receipts"]:
        r["limits"] = json.dumps(rules.limits_for(r))
        r["expires"] = until
        if approvers is not None:
            r["approvers"] = approvers
            r["po_total"] = inp.get("po_total")
            r["authority"] = rules.authority(approvers, r.get("extra_usd") or 0.0, r["po_total"])
        r.pop("decision_orders", None)
    keep = ("line", "unit_price", "qty", "ppv", "packaging", "moq", "decision", "limits", "expires",
            "approvers", "authority", "extra_usd", "po_total")
    with trace.span(run_id, inst, "relate", "save_receipts", version=inp["version"], n=len(inp["receipts"]),
                    receipts=[{k: r.get(k) for k in keep} for r in inp["receipts"]]):
        graph.save_receipts(inp["po"], inp["receipts"], inp["version"], inp["approver"])
    return {"boot": BOOT}


def receipts_for(ctx, inp: dict) -> dict:
    """Relate query: newest receipt per line (the first thing read back after a restart)."""
    run_id, inst = _ctxinfo(inp)
    with trace.span(run_id, inst, "relate", "receipts"):
        rc = graph.receipts(inp["po"])
    return {"receipts": {str(k): v for k, v in rc.items()}, "boot": BOOT}


def place_order(ctx, inp: dict) -> dict:
    """Place one order line. With check=True (our way and whole-PO re-approval) it first
    asks Relate whether this line already has an order record; a record that is only
    half written ('sent', no result) means we do not know if the order went through,
    so we look it up at the distributor by PO number + line before sending anything."""
    run_id, inst = _ctxinfo(inp)
    po, line, dist = inp["po"], inp["line"], inp.get("dist", "dk")
    ref = f"{po}-L{line:03d}-{dist}"
    how = "sent"
    kind = "order.place"
    conditions: dict = {}
    if inp.get("after_check") == "found":   # the manager asked the supplier, who has it: never sent again
        done = _settle_unknown(inp, po, line, dist, ref, "MUST_LOOKUP")
        if done:
            return done
        with trace.span(run_id, inst, "relate", "order_complete", line=line):
            graph.order_complete(po, line, dist, ref, {"status": "confirmed_by_person", "order_id": None},
                                 inp["qty"], inp["price"], "confirmed_by_person")
        trace.emit(run_id, inst, "step", "submit_order", line=line, how="confirmed_by_person")
        return {"line": line, "order_id": None, "how": "confirmed_by_person", "boot": BOOT, "dist": dist}
    confirmation = inp.get("confirmation")
    if inp.get("after_check") == "resend":   # the supplier says it has nothing: one more lookup first
        done = _settle_unknown(inp, po, line, dist, ref, "MUST_LOOKUP")
        if inp.get("guard"):
            rules.note(rules.db_for(run_id), "order.lookup", rules.target(line, dist),
                       "looked up after the manager's answer: " + (done or {}).get("how", "not found"), run_id, inst, line)
        if done:
            return done
        # The worker may have died after recording a timeout but before the engine
        # received the result. Replay that outcome instead of reusing the same answer.
        if confirmation and any(t.get("confirmation") == confirmation and t.get("how") == "unknown"
                                and t.get("line") == line and t.get("dist") == dist
                                and t.get("name") == "submit_order" for t in trace.read(run_id)):
            return {"line": line, "order_id": None, "how": "unknown", "boot": BOOT, "dist": dist,
                    "why": "previous resend had no answer"}
        how = "sent_after_lookup"
    # Then, as for every send, Rulegate decides on the approval, and the budget and Stop are checked
    # again before anything goes out (time has passed since the first send).
    if inp.get("check"):
        with trace.span(run_id, inst, "relate", "order_get", line=line):
            rec = graph.order_get(po, line, dist)
        if inp.get("guard"):   # Rulegate decides; the kill switch and the other breakers hold it if they must
            got = _ask_rules(inp, po, line, dist, ref, rec)
            if "how" in got:
                return got
            kind, how = got["kind"], (got["sent_how"] if how == "sent" else how)
            conditions = {"max_unit_price": got["max_price"], "backorder_ok": got["backorder_ok"]}
        else:
            if rec and rec["status"] not in ("sent", "processing"):
                return {"line": line, "order_id": rec["order_id"], "how": "already_recorded", "boot": BOOT}
            if rec:  # half written: request went out, result never recorded
                done = _settle_unknown(inp, po, line, dist, ref, "MUST_LOOKUP")
                if done:
                    return done
                how = "sent_after_lookup"
        with trace.span(run_id, inst, "relate", "order_begin", line=line):
            graph.order_begin(po, line, dist, ref, inp["qty"], inp["price"])
    _kill_point(inp, f"before_send:{line}")
    if inp.get("guard"):   # recorded before it goes out: a send uses up the lookup, so a resend after a crash looks up again
        rules.note(rules.db_for(run_id), kind, rules.target(line, dist), f"sending {ref}", run_id, inst, line)
    body = {"po": po, "line": line, "customer_ref": ref, "mpn": BY_LINE[line].mpn, "qty": inp["qty"],
            "unit_price": inp["price"], "dist": dist, **conditions}
    t = time.time()
    r, sends = None, None
    while r is None:
        try:
            r = _call(inp, "POST", "/orders", json=body, line=line, name="submit_order",
                      retry_timeouts=not inp.get("check") and sends is None)
        except httpx.HTTPStatusError as e:
            if not (inp.get("guard") and e.response.status_code == 409):
                raise
            # The supplier refused it: the price or stock moved after our last read. Nothing was
            # ordered; the line goes back to the manager with the supplier's numbers.
            got = e.response.json()
            trace.emit(run_id, inst, "step", "submit_order", line=line, status="refused_by_supplier",
                       unit_price=got.get("unit_price"), stock=got.get("stock"))
            return {"line": line, "order_id": None, "boot": BOOT, "dist": dist, "rules": ["approval-before-order"],
                    "how": "reask", "why": f"the supplier changed it before taking the order: USD {got.get('unit_price')} "
                                           f"a piece, {got.get('stock')} in stock"}
        except httpx.TimeoutException:
            # The request went out and no answer came back: it may still land. Never resend
            # blind; look it up first, the same way as after a crash.
            # sends of this order that got no answer, this one included, counted from the trace so a
            # crash does not reset the count
            sends = sum(1 for x in trace.read(run_id) if x["kind"] == "tool" and x["name"] == "submit_order"
                        and x.get("line") == line and x.get("status") in ("timeout", "504", "502"))
            done = _settle_unknown(inp, po, line, dist, ref, "MUST_LOOKUP")
            if inp.get("guard"):
                rules.note(rules.db_for(run_id), "order.lookup", rules.target(line, dist),
                           "looked up after a timeout: " + (done or {}).get("how", "not found"), run_id, inst, line)
            if done:
                return done
            how = "resent_after_timeout"
            if not inp.get("guard"):
                if sends > config.RESENDS_BEFORE_HOLD:   # no breaker in this way: give up
                    raise RuntimeError(f"line {line}: {sends} sends got no answer and none landed")
                continue
            # Not found yet, but an order that got no answer can still land after the last lookup, and
            # this supplier has no idempotency key: a resend now could make two orders. Nothing more is
            # sent from here. The workflow sends the manager one card for this line (only this line
            # waits); after the answer place_order runs again with it (after_check).
            trace.emit(run_id, inst, "step", "submit_order", line=line, dist=dist, how="unknown", sends=sends,
                       confirmation=confirmation)
            # Successful GETs reset the transport breaker, but repeated unanswered
            # writes for this supplier and line still warrant an operator stop.
            misses = sum(1 for event in trace.read(run_id)
                         if event["kind"] == "step" and event["name"] == "submit_order"
                         and event.get("line") == line and event.get("dist") == dist
                         and event.get("how") == "unknown")
            if misses == safety.MAX_SUPPLIER_ERRORS:
                safety.trip(run_id, inst, "supplier_errors", f"{misses} unanswered sends for {ref}", line=line)
            return {"line": line, "order_id": None, "how": "unknown", "boot": BOOT, "dist": dist,
                    "why": "sent, no answer, and the lookups found nothing"}
    res = r.json()
    if inp.get("guard"):
        safety.sent(run_id)
    trace.emit(run_id, inst, "step", "submit_order", line=line, ms=(time.time() - t) * 1000,
               order_id=res["order_id"], dist=dist, qty=inp["qty"], unit_price=inp["price"])
    _kill_point(inp, f"after_send:{line}")
    with trace.span(run_id, inst, "relate", "order_complete", line=line):
        graph.order_complete(po, line, dist, ref, res, inp["qty"], inp["price"], how)
        if inp.get("guard"):
            graph.link_order_decision(po, line, dist)
    return {"line": line, "order_id": res["order_id"], "how": how, "boot": BOOT, "dist": dist,
            "backorder": res["backorder"], "charged_unit_price": res["charged_unit_price"]}


def _ask_rules(inp: dict, po: str, line: int, dist: str, ref: str, rec: dict | None) -> dict:
    """Rulegate's decision on this order, acted on. Returns {'how': ...} when nothing is to be sent
    (already confirmed, found by the lookup, refused, or back to the manager), else the order's kind."""
    run_id, inst = _ctxinfo(inp)
    with trace.span(run_id, inst, "relate", "approval_and_budget", line=line):
        rc, budget = graph.receipt(po, line), graph.budget(po, line, dist)
    db, where = rules.db_for(run_id), rules.target(line, dist)
    safety.wait_while_stopped(run_id, inst, "order", line)
    if rules.expired(rc):
        rules.note(db, "approval.expired", where, "the approval ran out", run_id, inst, line)
    kind, why = rules.order_kind(rc, dist, inp["qty"], inp["price"], rec)
    v = rules.check(db, kind, where, why, run_id, inst, line)
    _decided(run_id, inst, po, line, dist, v)
    sent_how = "sent"
    # A prior lookup can satisfy Rulegate even when a worker died before sending.
    # An old miss is never evidence that the supplier still has no order.
    needs_lookup = v["decision"] == "do_first" and "order.lookup" in v["first"]
    stale_lookup = kind == "order.resend" and v["decision"] == "allow" and inp.get("after_check") != "resend"
    if needs_lookup or stale_lookup:
        done = _settle_unknown(inp, po, line, dist, ref, "MUST_LOOKUP")
        rules.note(db, "order.lookup", where, "looked up: " + (done or {}).get("how", "not found"), run_id, inst, line)
        if done:
            return done
        v, sent_how = rules.check(db, kind, where, why, run_id, inst, line), "sent_after_lookup"
        _decided(run_id, inst, po, line, dist, v)
    if v["decision"] == "block" and v["rules"] == ["never-order-twice"]:   # confirmed before: nothing to send
        return {"line": line, "order_id": rec["order_id"], "how": "already_recorded", "boot": BOOT, "qty": rec.get("qty")}
    if v["decision"] == "block":   # outside the approval: never sent, and the breaker holds the run
        safety.trip(run_id, inst, "outside_approval", f"line {line}: {why}", line=line, dist=dist, qty=inp["qty"],
                    unit_price=inp["price"], rules=v["rules"])
        safety.wait_while_stopped(run_id, inst, "order", line)
        return {"line": line, "order_id": None, "how": "refused", "why": why, "rules": v["rules"], "boot": BOOT, "dist": dist}
    if v["decision"] != "allow":   # the approval no longer covers it: back to the manager
        return {"line": line, "order_id": None, "boot": BOOT, "dist": dist, "rules": v["rules"],
                "how": "expired" if rules.expired(rc) else "reask", "why": "; ".join(v["why"]) or "approval no longer covers it"}
    over = safety.before_order(run_id, inst, line, inp["qty"], inp["price"], budget)   # spend and order-rate breakers
    if over:   # over the approved spend: never sent, even after a Resume
        return {"line": line, "order_id": None, "how": "refused", "why": over, "rules": ["approved-spend"], "boot": BOOT, "dist": dist}
    if rules.expired(rc):   # a breaker may have held it until the approval ran out
        rules.note(db, "approval.expired", where, "the approval ran out while the order was held", run_id, inst, line)
        return {"line": line, "order_id": None, "boot": BOOT, "dist": dist, "rules": ["approval-before-order"],
                "how": "expired", "why": "the approval ran out while the order was held"}
    lim = rules.limit_of(rc, dist)
    return {"kind": kind, "sent_how": sent_how, "max_price": lim["max_price"] if lim else inp["price"],
            "backorder_ok": bool((rc or {}).get("backorder_ok"))}


def _decided(run_id: str, inst: str, po: str, line: int, dist: str, v: dict) -> None:
    """Rulegate's decision also goes into the run's graph, linked to the rule's line in
    policy/purchasing.md and the offer it was made on, so 'why' is one walk in Relate."""
    with trace.span(run_id, inst, "relate", "save_decision", line=line):
        graph.save_decision(po, line, dist, v)


def _receipt_conflict(rows: list[dict], expected: dict) -> str | None:
    """A processing row only carries its line and supplier. A final receipt must match in full."""
    if len(rows) > 1:
        return "multiple supplier orders"
    if not rows:
        return None
    row = rows[0]
    if row.get("status") == "processing":
        if row.get("line") != expected["line"] or row.get("dist") != expected["dist"]:
            return "processing order does not match the requested order"
        return None
    if row.get("status") not in ("open", "accepted") or type(row.get("order_id")) is not int or row["order_id"] <= 0:
        return "invalid supplier receipt"
    if any(row.get(k) != value for k, value in expected.items()):
        return "supplier receipt does not match the requested order"
    return None


def _settle_unknown(inp: dict, po: str, line: int, dist: str, ref: str, reason: str) -> dict | None:
    """An order whose result we never saw: look it up by PO + line at the distributor.
    Found -> complete the record and send nothing. Still processing -> record as pending,
    never resend. Not found -> look again a few times (a late request can still land),
    and only then return None so the caller sends it."""
    run_id, inst = _ctxinfo(inp)
    found, attempt = [], 0
    expected = {"customer_ref": ref, "line": line, "dist": dist, "mpn": BY_LINE[line].mpn, "qty": inp["qty"]}
    processing_seen = False
    waits = [0.0] + [config.scaled(config.CLIENT_TIMEOUT_S) * 2 ** k for k in range(config.LATE_LANDING_RECHECKS)]
    for wait in waits:
        time.sleep(wait)
        for _ in range(config.PROCESSING_RECHECKS + 1):
            r = _call(inp, "GET", "/orders", params={"po": po, "line": line, "dist": dist},
                      line=line, name="lookup_order")
            found = r.json()["orders"]
            conflict = _receipt_conflict(found, expected)
            if not found and processing_seen:
                conflict = "processing order disappeared"
            if conflict:
                trace.emit(run_id, inst, "step", "lookup_order", line=line, reason=reason, dist=dist,
                           status="conflict", detail=conflict, found=len(found), order_ids=[o.get("order_id") for o in found])
                raise RuntimeError(f"{ref}: {conflict}, manual reconciliation required")
            trace.emit(run_id, inst, "step", "lookup_order", line=line, reason=reason, attempt=attempt, dist=dist,
                       found=len(found), found_status=[o["status"] for o in found],
                       order_ids=[o["order_id"] for o in found])
            attempt += 1
            if found and found[0]["status"] == "processing":
                processing_seen = True
                time.sleep(config.scaled(config.PROCESSING_WAIT_S))
                continue
            break
        if found:
            break
    if not found and inp.get("check"):
        existing = graph.order_get(po, line, dist)
        if existing and existing["status"] != "sent":
            trace.emit(run_id, inst, "step", "lookup_order", line=line, reason=reason, dist=dist,
                       status="conflict", detail="previously recorded order disappeared", found=0)
            raise RuntimeError(f"{ref}: {existing['status']} order disappeared, manual reconciliation required")
    if found and found[0]["status"] != "processing":
        o = found[0]
        with trace.span(run_id, inst, "repair", "merge_half_record", line=line, reason="REPAIR", tool_calls=0):
            graph.order_complete(po, line, dist, ref, o, o["qty"], o["unit_price"], "found_by_lookup")
        return {"line": line, "order_id": o["order_id"], "how": "found_by_lookup", "boot": BOOT, "dist": dist,
                "backorder": o["backorder"], "charged_unit_price": o["charged_unit_price"]}
    if found:  # still processing after the re-checks: record as pending, never resend
        graph.order_complete(po, line, dist, ref, {"status": "processing", "order_id": -1},
                             inp["qty"], inp["price"], "pending")
        return {"line": line, "order_id": -1, "how": "pending", "boot": BOOT, "dist": dist}
    return None


def card_options(qty: int, rc: dict, off: dict, alt_offers: list[dict], expired: bool = False) -> list[dict]:
    """The options on a changed line's card. Code writes them (orders, quantities, prices); the
    model only words the card around them."""
    options = []
    short = max(0, qty - off["stock"])
    over = rules.above_variance(off["unit_price"], rc)
    if short > 0:
        for ao in alt_offers:
            if ao["stock"] >= short:
                cost = off["stock"] * off["unit_price"] + short * ao["unit_price"]
                options.append({"id": "split", "orders": [
                    {"dist": off["dist"], "qty": off["stock"], "unit_price": off["unit_price"]},
                    {"dist": ao["dist"], "qty": short, "unit_price": ao["unit_price"]}],
                    "extra_usd": round(cost - qty * rc["unit_price"], 2), "on_time": True,
                    "text": f"Buy {off['stock']} here and {short} from the second approved supplier "
                            f"(USD {ao['unit_price']}): line total USD {cost:.2f}, "
                            f"USD {cost - qty * rc['unit_price']:.2f} over approval."})
        options.append({"id": "wait", "orders": [{"dist": off["dist"], "qty": qty, "unit_price": off["unit_price"]}],
                        "extra_usd": round(qty * (off["unit_price"] - rc["unit_price"]), 2), "on_time": False,
                        "backorder_ok": True,
                        "text": f"Buy {off['stock']} here, the other {short} wait {off['lead_weeks']} weeks."})
    elif over:
        options.append({"id": "accept", "orders": [{"dist": off["dist"], "qty": qty, "unit_price": off["unit_price"]}],
                        "extra_usd": round(qty * (off["unit_price"] - rc["unit_price"]), 2), "on_time": True,
                        "text": f"Accept the new price USD {off['unit_price']} (was USD {rc['unit_price']})."})
        for ao in alt_offers:
            if ao["stock"] >= qty:
                options.append({"id": f"alt_{ao['dist']}", "orders": [{"dist": ao["dist"], "qty": qty, "unit_price": ao["unit_price"]}],
                                "extra_usd": round(qty * (ao["unit_price"] - rc["unit_price"]), 2), "on_time": True,
                                "text": f"Buy all {qty} from the second approved supplier (USD {ao['unit_price']})."})
    else:  # packaging / MOQ / EOL change, or the approval expired
        back = (off["packaging"] == rc.get("packaging", off["packaging"]) and off["moq"] == rc.get("moq", off["moq"])
                and off.get("status") not in ("EOL", "LTB"))   # a change read earlier that is gone again now
        text = (f"Approve again: {qty} at USD {off['unit_price']} (the approval expired before it was ordered)."
                if expired else f"Order as approved: {qty} at USD {off['unit_price']} (the change read earlier is gone now)."
                if back else f"Accept: {off['packaging']}, MOQ {off['moq']}, status {off.get('status')}.")
        options.append({"id": "accept", "orders": [{"dist": off["dist"], "qty": max(qty, off["moq"]), "unit_price": off["unit_price"]}],
                        "extra_usd": round(max(qty, off["moq"]) * off["unit_price"] - qty * rc["unit_price"], 2),
                        "on_time": True, "text": text})
    options.append({"id": "skip", "orders": [], "extra_usd": 0, "on_time": False,
                    "text": "Do not buy this line for now (this batch cannot be finished)."})
    return options


def write_card(ctx, inp: dict) -> dict:
    """Model call 2: one changed line becomes one ask card with two or three options.
    Alternate sources come from Relate (same part, other authorized distributors)."""
    run_id, inst = _ctxinfo(inp)
    line, rc, off = inp["line"], inp["receipt"], inp["offer"]
    qty, expired = rc["qty"], inp.get("why") == "expired"
    with trace.span(run_id, inst, "relate", "alternates", line=line):
        alts = graph.alternates(inp["po"], line)
    alt_offers = []
    for a in alts:
        r = _call(inp, "GET", f"/products/{a['mpn']}", params={"dist": a["dist"], "line": line},
                  line=line, name="read_offer:alternate")
        trace.emit(run_id, inst, "step", "read_offer:alternate", line=line, reason="CHANGED_LINE")
        alt_offers.append(r.json())
    options = card_options(qty, rc, off, alt_offers, expired)
    # Context for the model's card: this line's history (approvals and the last reads), which
    # this code reads through Relate's read-only MCP server and puts in the prompt. The model
    # itself has no tools; the read-only server means this path cannot change a record either.
    history = None
    with trace.span(run_id, inst, "relate", "mcp_read_why", line=line) as h:
        try:
            from . import memory
            with trace.for_instance(inst, inp.get("po")):
                w = memory.shared().why(inp["po"], line, min_seq=off.get("seq")) or {}
            history = {"approvals": w.get("approvals", []), "reads": w.get("reads", [])[-3:]}
            h["via"] = "mcp"
        except Exception as e:  # the MCP server is optional; the card is still written from code
            h["via"] = f"unavailable:{type(e).__name__}"
    if inp.get("guard"):
        safety.before_model(run_id, inst, "ask_card")
    t = time.time()
    with trace.for_instance(inst, inp.get("po")):
        card, usage = model.ask_card({"line": line, "mpn": BY_LINE[line].mpn, "qty": qty,
                                      **({"why": "the approval expired"} if expired else {})}, rc, off, options, history)
    trace.emit(run_id, inst, "model", "ask_card", line=line, reason="CHANGED_LINE",
               ms=(time.time() - t) * 1000, **usage)
    card["options_full"] = options
    if inp.get("gate"):   # the rule behind the question, with where it is written
        card["rule"] = {"text": inp["gate"].get("rule_text"), "why": inp["gate"].get("why")}
    card["approved"] = {"unit_price": rc["unit_price"], "qty": qty, "ppv": rc["ppv"]}
    card["now"] = off
    with trace.span(run_id, inst, "relate", "ask_create", line=line, reason="CHANGED_LINE"):
        graph.ask_create(f"{inst}:decision", inst, "decision", inp["po"], [line], "line", card)
    return {"card": card, "boot": BOOT}


def unknown_card(ctx, inp: dict) -> dict:
    """An order or an expedite got no answer and the lookups found nothing: it may still land, and the
    supplier has no idempotency key. One card to the manager for that line: ask the supplier, then say
    whether it has it. Code writes it (no model call); the ask has a fixed id, so a card written again
    after a kill is the same card."""
    run_id, inst = _ctxinfo(inp)
    line, ev, b = inp["line"], inp["event"], BY_LINE[inp["line"]]
    if inp.get("what") == "expedite":
        title = f"Was the expedite for line {line} charged?"
        options = [{"id": "found", "text": "The supplier charged it: pay nothing more"},
                   {"id": "resend", "text": "The supplier did not: look once more, then ask again"}]
    else:
        title = f"Did the supplier get the order for line {line}?"
        options = [{"id": "found", "text": "The supplier has it: send nothing"},
                   {"id": "resend", "text": "The supplier does not have it: look once more, then send"}]
    card = {"title": title, "note": "Sent, no answer, not found by the lookups. It may still land: ask the supplier.",
            "order": {"qty": inp.get("qty"), "unit_price": inp.get("price"), "dist": inp.get("dist")},
            "options_full": [{**o, "extra_usd": 0.0} for o in options]}
    with trace.span(run_id, inst, "relate", "ask_create", ask=ev, line=line):
        graph.ask_create(f"{inst}:{ev}", inst, ev, inp["po"], [line], "unknown", card)
    trace.emit(run_id, inst, "step", "unknown_card", line=line, event=ev, what=inp.get("what", "order"), part=b.name)
    return {"line": line, "event": ev, "boot": BOOT}


def ask_housekeeping(ctx, inp: dict) -> dict:
    run_id, inst = _ctxinfo(inp)
    trace.emit(run_id, inst, "step", inp["what"], line=inp.get("line"), event=inp.get("event"),
               **({"to": inp.get("to")} if inp.get("to") else {}))
    if inp["what"] == "expire":
        graph.ask_status(inp["ask_id"], "expired")
    if inp["what"] == "escalate":   # rule 8: the question now waits for the approver's deputy
        graph.ask_escalate(inp["ask_id"], inp["to"], inp["from"])
    return {"boot": BOOT}


def reconcile(ctx, inp: dict) -> dict:
    """Read acknowledgements once, then repair what came back: sort by line, drop
    duplicates by (line, order id), read irregular notes with the model, compare the
    acknowledged price with the receipt (flag for the manager, never change the order)."""
    run_id, inst = _ctxinfo(inp)
    raw, how = _acks_by_pubsub(inp)
    if raw is None:
        r = _call(inp, "GET", "/acks", params={"po": inp["po"]}, line=None, name="read_acks")
        raw, how = r.json()["acks"], "asked"
    t = time.time()
    for a in raw:
        if a.get("line") is None:   # the supplier named the part, not the line: find the line in the run's memory
            a["line"], a["matched_by"] = _line_for(inp, a)
    seen, acks, dupes, unmatched = set(), [], 0, []
    for a in raw:
        if a.get("line") is None:   # no line found for it: a person looks
            unmatched.append(a)
            continue
        key = (a["line"], a["order_id"])
        if key in seen:
            dupes += 1
            continue
        seen.add(key)
        acks.append(a)
    disorder = sum(1 for i in range(1, len(acks)) if acks[i]["line"] < acks[i - 1]["line"])
    acks.sort(key=lambda a: (a["line"], a["order_id"]))
    trace.emit(run_id, inst, "repair", "sort_dedupe_acks", reason="REPAIR" if (dupes or disorder) else None,
               ms=(time.time() - t) * 1000, tool_calls=0, tokens=0, out_of_order=disorder, duplicates=dupes,
               acks=len(raw), arrived_by=how)
    for a in acks:
        if a["unit_price"] is None and a["note"]:
            if inp.get("guard"):
                safety.before_model(run_id, inst, "read_ack")
            t = time.time()
            with trace.for_instance(inst, inp.get("po")):
                ans, usage = model.read_ack(a["note"], a.get("qty"), a["line"])
            trace.emit(run_id, inst, "model", "read_ack", line=a["line"], ms=(time.time() - t) * 1000, **usage)
            a["unit_price"], a["guessed"], repair = ack_price(a["note"], ans.get("unit_price"), bool(usage.get("fallback")))
            if repair:
                trace.emit(run_id, inst, "repair", repair, line=a["line"], reason="REPAIR",
                           price=a["unit_price"], read=ans.get("unit_price"))
    with trace.span(run_id, inst, "relate", "receipts"):
        rc = graph.receipts(inp["po"])
    flags = [{"line": None, "order_id": a.get("order_id"), "ack": a.get("unit_price"), "approved": None,
              "why": "no PO line found for this acknowledgement"} for a in unmatched]
    for a in acks:
        rr = rc.get(a["line"])
        if rr and a["unit_price"] is None:   # nothing to check the bill against: a person looks
            flags.append({"line": a["line"], "ack": None, "approved": rr["unit_price"], "why": "no confirmed USD price"})
        elif rr and a.get("guessed") and rules.above_variance(a["unit_price"], rr, 1e-9) and not rr.get("decision"):
            # above the approval as the plain rule reads it: the manager gets the card, which names the price
            flags.append({"line": a["line"], "ack": a["unit_price"], "approved": rr["unit_price"], "why": "above the approval",
                          "read_by": "plain rule"})
        elif rr and a.get("guessed"):
            flags.append({"line": a["line"], "ack": a["unit_price"], "approved": rr["unit_price"],
                          "why": "price read by the plain rule after the model's answer failed its check"})
        elif rr and rules.above_variance(a["unit_price"], rr, 1e-9) and not rr.get("decision"):
            flags.append({"line": a["line"], "ack": a["unit_price"], "approved": rr["unit_price"], "why": "above the approval"})
    return {"acks": len(acks), "duplicates_dropped": dupes, "out_of_order": disorder, "flags": flags, "boot": BOOT,
            "arrived_by": how}


# "USD 0.1944 per unit": a price the note states per piece, in so many words
_PER_PIECE = re.compile(r"USD\s*(\d{1,3}(?:[ ,]\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*(?:per|/|a|each)\s*(?:unit|piece|pc|pcs)\b", re.I)


def ack_price(note: str, read: float | None, failed: bool) -> tuple[float | None, bool, str | None]:
    """The price an acknowledgement is checked at: (price, read by the plain rule, the repair made).
    The model's reading of a note is a reading of the supplier's free text, never a confirmed value on
    its own: when the note states a price per piece in so many words (USD 0.1944 per unit) higher than
    the reading, the highest such price is checked, so a line is never cleared below what the
    supplier's own words state. With no reading, a price stated per piece is taken."""
    stated = [float(re.sub(r"[ ,]", "", m.group(1))) for m in _PER_PIECE.finditer(note or "")]
    if read is None:
        return (stated[0], True, "ack_price_per_piece") if stated else (None, failed, None)
    if stated and max(stated) > read * (1 + 1e-6) + 1e-9:
        return max(stated), True, "ack_price_stated_higher"
    return read, failed, None


def _line_for(inp: dict, a: dict) -> tuple[int | None, list | None]:
    """The PO line an acknowledgement is about when it names only the part: Relate's full-text and
    vector search over this PO's parts list, fused in one statement (graph.Q_SEARCH_PARTS), read
    through the read-only MCP server. The line is taken only when one hit clearly leads; else no
    line, and the ack goes to a person."""
    run_id, inst = _ctxinfo(inp)
    with trace.span(run_id, inst, "relate", "match_ack_line", order_id=a.get("order_id")) as h:
        try:
            from . import memory
            with trace.for_instance(inst, inp.get("po")):
                hits = memory.shared().search(inp["po"], a.get("note") or "", 3)
            h["via"] = "mcp"
        except Exception as e:   # noqa: BLE001  the MCP server is optional
            hits = graph.search_parts(inp["po"], a.get("note") or "", 3)
            h["via"] = f"bolt:{type(e).__name__}"
        clear = bool(hits) and set(hits[0]["found_by"]) == {"vector", "words"} and (len(hits) == 1 or hits[0]["score"] > hits[1]["score"])
        h.update(line=hits[0]["line"] if clear else None, found_by=hits[0]["found_by"] if clear else None,
                 hits=[[x["line"], x["score"]] for x in hits])
    return (hits[0]["line"], hits[0]["found_by"]) if clear else (None, None)


ACK_TOPIC = "acks"


def _acks_by_pubsub(inp: dict) -> tuple[list | None, str]:
    """The acknowledgements through Dapr pub/sub, on one topic, `acks` (Catalyst's managed broker
    allows ten topics, so not one per PO or per sending): subscribe first, then ask the supplier to
    send; each sending has its own id, and only messages with this PO and this id are kept. Every
    message is confirmed to the broker as it is read, so one left from an earlier sending or a killed
    worker is dropped for good, and the wait goes on while such messages are still coming. Missing
    ones after the wait: ask for a new sending, once. Returns (None, "asked") when pub/sub is not
    there or the messages did not all come, and the caller asks the supplier instead."""
    import queue
    import threading
    import uuid
    run_id, inst = _ctxinfo(inp)
    po, t = inp["po"], time.time()
    try:
        from dapr.clients import DaprClient
        client = DaprClient()
    except Exception as e:   # noqa: BLE001
        trace.emit(run_id, inst, "tool", "subscribe_acks", status="unavailable", why=repr(e)[:160])
        return None, "asked"
    try:
        for attempt in (1, 2):
            nonce = uuid.uuid4().hex[:12]
            topic = ACK_TOPIC
            try:
                sub = client.subscribe(pubsub_name="pubsub", topic=topic)
            except Exception as e:   # noqa: BLE001
                trace.emit(run_id, inst, "tool", "subscribe_acks", status="unavailable", why=repr(e)[:160])
                return None, "asked"
            inbox: queue.Queue = queue.Queue()
            done = threading.Event()

            def pump(sub=sub, inbox=inbox, done=done):   # next_message() blocks with no timeout: its own thread
                while not done.is_set():
                    try:
                        m = sub.next_message()
                    except Exception:   # noqa: BLE001  stream closed
                        return
                    if m is not None:
                        inbox.put(m)
            threading.Thread(target=pump, daemon=True).start()
            try:
                r = _call(inp, "POST", "/acks/publish", params={"po": po, "nonce": nonce}, line=None, name="publish_acks")
                pub = r.json()
                if pub.get("of") == 0:
                    return [], "pubsub"
                if not pub.get("published"):
                    trace.emit(run_id, inst, "tool", "publish_acks", status="not_sent", why=pub.get("why"))
                    return None, "asked"
                # network time does not shrink with the demo's time scale: through a remote sidecar a
                # message takes about 0.2 s to publish, so wait for the count, not only the scaled 20 s
                n = pub["of"]
                start = time.time()
                until, got, seen = start + max(config.scaled(20), 0.4 * n), {}, 0
                while len(got) < n and time.time() < until:
                    try:
                        m = inbox.get(timeout=max(0.05, until - time.time()))
                    except queue.Empty:
                        break
                    seen += 1
                    body = m.data() if isinstance(m.data(), dict) else json.loads(m.data())
                    if body.get("po") == po and body.get("nonce") == nonce and body.get("n") == n:
                        got[body["seq"]] = body["ack"]
                    else:   # an old message still draining: wait for it to pass, within a hard limit
                        until = min(max(until, time.time() + config.scaled(20)), start + 600)
                    sub.respond_success(m)
            finally:
                done.set()
                try:
                    sub.close()
                except Exception:   # noqa: BLE001
                    pass
            if len(got) == n:
                trace.emit(run_id, inst, "tool", "subscribe_acks", status="200", ms=(time.time() - t) * 1000, acks=n,
                           topic=topic, attempt=attempt)
                return [got[k] for k in range(n)], "pubsub"
            trace.emit(run_id, inst, "retry", "publish_acks", reason="MISSING_ACKS", got=len(got), of=n, seen=seen)
        trace.emit(run_id, inst, "tool", "subscribe_acks", status="incomplete")
        return None, "asked"
    finally:
        try:
            client.close()
        except Exception:   # noqa: BLE001
            pass


def approval_package(ctx, inp: dict) -> dict:
    """What the manager approves the PO on (A): for every line the offer chosen under rule 7, the
    offers it was compared with, the line matcher's reason, whether it is the only approved source,
    and each supplier's delivery record from Relate. Built once as an activity, so after a crash
    the manager still sees the same package (Dapr keeps its result), and saved in Relate by its
    hash, which every approval of the PO names."""
    run_id, inst = _ctxinfo(inp)
    weeks = rules.RULESET["limits"]["need_within_weeks"]
    lines, out = inp["lines"], []
    for l in lines:
        offers = l["offers"]
        chosen = rules.pick_offer(offers, l["qty"], weeks)
        row = {"line": l["line"], "part": l.get("part"), "qty": l["qty"], "why": inp["reasons"].get(str(l["line"]))
               or inp["reasons"].get(l["line"]), "sole_source": len(offers) == 1,
               "chosen": {**{k: chosen[k] for k in ("dist", "unit_price", "stock", "lead_weeks")},
                          "total_usd": round(chosen["unit_price"] * l["qty"], 2)},
               "compared": [{**{k: o[k] for k in ("dist", "unit_price", "stock", "lead_weeks")},
                             "total_usd": round(o["unit_price"] * l["qty"], 2),
                             "more_usd": round((o["unit_price"] - chosen["unit_price"]) * l["qty"], 2)}
                            for o in offers if o is not chosen]}
        out.append(row)
    with trace.span(run_id, inst, "relate", "supplier_records"):
        rec = {d: graph.supplier_record(d, inp["po"]) for d in sorted({o["dist"] for l in lines for o in l["offers"]})}
    for r in rec.values():
        r["on_time_pct"] = round(100 * r["on_time"] / r["deliveries"], 1) if r["deliveries"] else None
    summary = {"lines": len(out), "total_usd": round(sum(r["chosen"]["total_usd"] for r in out), 2),
               "compared_lines": sum(1 for r in out if r["compared"]),
               "sole_source_lines": sum(1 for r in out if r["sole_source"]),
               "saved_vs_next_offer_usd": round(sum(min(c["more_usd"] for c in r["compared"]) for r in out if r["compared"]), 2),
               "chosen_not_primary": [r["line"] for r in out if r["chosen"]["dist"] != "dk"],
               "suppliers": rec}
    import hashlib
    h = hashlib.sha256(json.dumps({"summary": summary, "lines": out}, sort_keys=True, default=str).encode()).hexdigest()[:16]
    with trace.span(run_id, inst, "relate", "save_package", package=h):
        graph.save_package(inp["po"], h, summary, out)
    trace.emit(run_id, inst, "step", "approval_package", package=h, **{k: summary[k] for k in
               ("lines", "total_usd", "compared_lines", "sole_source_lines", "saved_vs_next_offer_usd")})
    return {"hash": h, "summary": summary, "lines": out, "boot": BOOT}


def delivery_status(ctx, inp: dict) -> dict:
    """One weekly look at the PO's deliveries (B): per line what arrived, when the rest comes, and
    whether it comes after production starts (rule 9). Saved in Relate, where it becomes each
    supplier's delivery record for later approvals."""
    run_id, inst = _ctxinfo(inp)
    _kill_point(inp, f"ctb:{inp['week']}")
    r = _call(inp, "GET", "/deliveries", params={"po": inp["po"]}, line=None, name="delivery_status")
    # Each delivery row is a cumulative snapshot, not a shipment delta.
    unique = {}
    for row in r.json()["orders"]:
        key = (row["dist"], row["order_id"])
        if key in unique and unique[key] != row:
            raise RuntimeError(f"Conflicting delivery snapshots for {key}")
        unique[key] = row
    orders = list(unique.values())
    start = rules.RULESET["limits"]["build"]["start_week"]
    by: dict[int, dict] = {}
    for o in orders:
        x = by.setdefault(o["line"], {"line": o["line"], "ordered": 0, "received": 0, "eta_week": 0.0, "orders": [],
                                      "slipped": False})
        x["ordered"] += o["qty"]
        x["received"] += o["received"]
        if o["received"] < o["qty"]:
            x["eta_week"] = max(x["eta_week"], o["eta_week"])
        x["orders"].append({k: o[k] for k in ("order_id", "dist", "qty", "received", "eta_week", "expedites", "unit_price")})
        x["slipped"] = x["slipped"] or o["slipped"]
    for x in by.values():
        x["still_to_come"] = x["ordered"] - x["received"]
        x["late"] = x["still_to_come"] > 0 and x["eta_week"] > start + 1e-9
    week_now = max([o["week_now"] for o in orders] or [0.0])
    missing = [b.line for b in BOM if b.line not in by]
    buildable = min([by[b.line]["received"] // b.qty_per_bike if b.line in by else 0 for b in BOM])
    # Clear to build only when every line of the BOM has all its pieces in: a line never ordered,
    # skipped, or ordered short keeps the build waiting (an empty PO is not done).
    done = not missing and all(by[b.line]["received"] >= b.qty for b in BOM)
    with trace.span(run_id, inst, "relate", "save_deliveries", week=inp["week"]):
        graph.save_deliveries(inp["po"], orders, week_now, done)
    late = sorted(x["line"] for x in by.values() if x["late"])
    trace.emit(run_id, inst, "step", "delivery_status", week=inp["week"], week_now=week_now, late=late,
               lines_received=sum(1 for x in by.values() if x["still_to_come"] == 0), lines=len(by),
               bikes_buildable=buildable, missing=missing, done=done)
    last = max([o["eta_week"] for o in orders] or [0.0])   # when the last piece arrived, or will
    return {"week_now": week_now, "start_week": start, "parts_in_by_week": last, "lines": {str(k): v for k, v in by.items()}, "late": late,
            "missing": missing, "bikes_buildable": buildable, "done": done, "boot": BOOT}


def replan_options(x: dict, start: int, unit_price: float) -> list[dict]:
    """The two answers code offers for a late part: pay the supplier's fee to expedite the pieces
    still to come, or start production in the week they arrive."""
    import math
    fee = round(unit_price * rules.RULESET["limits"]["build"]["expedite_fee"], 4)
    extra = round(fee * x["still_to_come"], 2)
    later = int(math.ceil(x["eta_week"]))
    return [{"id": "expedite", "orders": [], "extra_usd": extra, "on_time": True, "fee_per_unit": fee,
             "text": f"Pay USD {fee} a piece to expedite the {x['still_to_come']} pcs still to come: "
                     f"USD {extra} in all, here a week after paying."},
            {"id": "start_later", "orders": [], "extra_usd": 0, "on_time": False, "start_week": later,
             "text": f"Start production in week {later} instead of week {start}; nothing extra to pay."}]


def replan_card(ctx, inp: dict) -> dict:
    """A part arrives after production starts: the card writer words one card with two options
    code wrote, pay to expedite or start later (rule 9)."""
    run_id, inst = _ctxinfo(inp)
    x, start = inp["status"], inp["start_week"]
    b = BY_LINE[x["line"]]
    options = replan_options(x, start, min(o["unit_price"] for o in x["orders"]))
    delivery = {"ordered": x["ordered"], "still_to_come": x["still_to_come"], "eta_week": x["eta_week"],
                "start_week": start, "supplier_slipped": x["slipped"]}
    if inp.get("guard"):
        safety.before_model(run_id, inst, "ask_card")
    t = time.time()
    with trace.for_instance(inst, inp.get("po")):
        card, usage = model.replan_card({"line": x["line"], "part": b.name or b.description}, delivery, options)
    trace.emit(run_id, inst, "model", "ask_card", line=x["line"], reason="LATE_PART", ms=(time.time() - t) * 1000, **usage)
    card["options_full"] = options
    card["delivery"] = delivery
    with trace.span(run_id, inst, "relate", "ask_create", line=x["line"], reason="LATE_PART"):
        graph.ask_create(f"{inst}:replan", inst, "replan", inp["po"], [x["line"]], "replan", card)
    return {"card": card, "boot": BOOT}


def record_replan(ctx, inp: dict) -> dict:
    """The manager's answer to a late part, with who signed: an expedite answer from someone whose
    authority covers it (rule 8) is what lets Rulegate allow the expedite (rule 9)."""
    run_id, inst = _ctxinfo(inp)
    n, ch = inp["line"], inp["choice"]
    auth = rules.authority(inp["approvers"], ch.get("extra_usd") or 0.0)
    if inp.get("guard") and ch["id"] == "expedite" and auth == "ok":
        rules.note(rules.db_for(run_id), "approve.expedite", rules.target(n),
                   f"{' and '.join(inp['approvers'])}: expedite, USD {ch['extra_usd']}", run_id, inst, n)
    trace.emit(run_id, inst, "relate", "save_replan", line=n, decision=ch["id"], approvers=inp["approvers"],
               authority=auth, extra_usd=ch.get("extra_usd"), status="ok")
    return {"authority": auth, "boot": BOOT}


def expedite_order(ctx, inp: dict) -> dict:
    """Pay to expedite one line's open order (rule 9): Rulegate first, then a lookup, so an expedite
    whose answer was lost is never paid twice."""
    run_id, inst = _ctxinfo(inp)
    n = inp["line"]
    out = []
    for o in inp["orders"]:
        if o["received"] >= o["qty"]:
            continue
        where = rules.target(n, o["dist"])
        v = rules.check(rules.db_for(run_id), "order.expedite", where, f"order {o['order_id']}", run_id, inst, n) \
            if inp.get("guard") else {"decision": "allow", "rules": []}
        if v["decision"] != "allow":
            out.append({"order_id": o["order_id"], "how": "refused", "rules": v["rules"]})
            continue
        def paid_before(waits: int) -> bool:
            """Look the order up; after a send with no answer, look again a few times (1x, 2x, 4x the
            client timeout) before calling it lost: a slow expedite may still land (rule 9)."""
            for k in range(waits + 1):
                if k:
                    time.sleep(config.scaled(config.CLIENT_TIMEOUT_S) * 2 ** (k - 1))
                now = _call(inp, "GET", "/deliveries", params={"po": inp["po"]}, line=n, name="expedite_lookup").json()["orders"]
                if next(x for x in now if x["order_id"] == o["order_id"])["expedites"] > 0:
                    return True
            return False
        # A send that an earlier worker began and never saw answered counts as unanswered (its record says so).
        mine = [t.get("how") for t in trace.read(run_id) if t["kind"] == "step" and t["name"] == "expedite"
                and t.get("order_id") == o["order_id"]]
        unanswered = 1 if "sending" in mine and "sent" not in mine else 0
        used = False
        for attempt in range(1 + config.RESENDS_BEFORE_HOLD):
            if paid_before(config.LATE_LANDING_RECHECKS if unanswered else 0):   # paid before: answer lost, or the worker died after sending
                trace.emit(run_id, inst, "step", "expedite", line=n, order_id=o["order_id"], how="found_by_lookup")
                out.append({"order_id": o["order_id"], "how": "found_by_lookup"})
                break
            if unanswered and inp.get("guard"):
                # Not found, but an expedite that got no answer can still land after the last lookup and
                # the supplier charges every request: the manager checks with the supplier first. The
                # answer comes back in after_check and is used once; a resend with no answer asks again.
                said = None if used else (inp.get("after_check") or {}).get(str(o["order_id"]))
                if said is None:
                    trace.emit(run_id, inst, "step", "expedite", line=n, order_id=o["order_id"], how="unknown")
                    out.append({"order_id": o["order_id"], "how": "unknown"})
                    break
                used = True
                if said == "found":
                    trace.emit(run_id, inst, "step", "expedite", line=n, order_id=o["order_id"], how="confirmed_by_person")
                    out.append({"order_id": o["order_id"], "how": "confirmed_by_person"})
                    break
                if said != "resend":   # the question ran out: nothing more is paid
                    trace.emit(run_id, inst, "step", "expedite", line=n, order_id=o["order_id"], how="unknown_expired")
                    out.append({"order_id": o["order_id"], "how": "unknown_expired"})
                    break
            _kill_point(inp, f"before_expedite:{n}")
            safety.wait_while_stopped(run_id, inst, "expedite", n)   # an expedite spends money: Stop holds it
            now = _call(inp, "GET", "/deliveries", params={"po": inp["po"]}, line=n, name="expedite_lookup").json()["orders"]
            cur = next(x for x in now if x["order_id"] == o["order_id"])
            # A delayed charge can land while Stop is holding this worker.
            if cur["expedites"] > 0:
                trace.emit(run_id, inst, "step", "expedite", line=n, order_id=o["order_id"], how="found_by_lookup")
                out.append({"order_id": o["order_id"], "how": "found_by_lookup"})
                break
            if cur["received"] >= cur["qty"]:   # everything arrived while the answer was on its way: nothing to pay for
                trace.emit(run_id, inst, "step", "expedite", line=n, order_id=o["order_id"], how="arrived_meanwhile")
                out.append({"order_id": o["order_id"], "how": "arrived_meanwhile", "charged_usd": 0.0})
                break
            trace.emit(run_id, inst, "step", "expedite", line=n, order_id=o["order_id"], how="sending")
            try:
                r = _call(inp, "POST", f"/orders/{o['order_id']}/expedite", json={"fee_per_unit": inp["fee_per_unit"]},
                          line=n, name="expedite", retry_timeouts=False)
            except httpx.TimeoutException:   # it may have landed: look it up, again and again, before anything else
                trace.emit(run_id, inst, "step", "expedite", line=n, order_id=o["order_id"], how="no_answer",
                           reason="MUST_LOOKUP")
                unanswered += 1
                continue
            trace.emit(run_id, inst, "step", "expedite", line=n, order_id=o["order_id"], how="sent",
                       charged_usd=r.json().get("charged_usd"))
            _kill_point(inp, f"after_expedite:{n}")
            out.append({"order_id": o["order_id"], "how": "sent", "charged_usd": r.json().get("charged_usd")})
            break
        else:
            out.append({"order_id": o["order_id"], "how": "no_answer"})
    return {"line": n, "orders": out, "boot": BOOT}


def finish(ctx, inp: dict) -> dict:
    run_id, inst = _ctxinfo(inp)
    trace.emit(run_id, inst, "step", "finish", summary=inp.get("summary"))
    return {"boot": BOOT}


ALL = [approval_package, delivery_status, replan_card, record_replan, expedite_order, unknown_card,
       expand_bom, read_offer, match_batch, ack_card, draft_po, request_approval, record_receipts, receipts_for, place_order,
       write_card, ask_housekeeping, reconcile, finish]
