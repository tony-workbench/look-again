"""The activity that places one order line, and the lookup of an order whose answer was lost.

The ways in, in this order: the manager's word on an order that got no answer (after_check), our own
order record, Rulegate's decision and the breakers, then one send. A send that gets no answer is
looked up, never sent again blind.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Mapping
from dataclasses import dataclass, replace
from functools import partial
from typing import cast

import httpx

from . import activities_base as base
from . import config, graph, rules, safety, supplier, trace
from .bom import BY_LINE
from .records import How, InstanceId, LineNo, OrderRecord, Receipt, RunId


def may_have_landed(status: object) -> bool:
    """Whether a send with this status in the trace got no answer and may still have landed (supplier.call)."""
    said = str(status)
    return said in ("timeout", "dropped") or (said.startswith("5") and said != "503")


@dataclass(frozen=True)
class Order:
    """One order line to place: what is sent, and which checks this way of working makes."""

    inp: dict
    run: RunId
    inst: InstanceId
    po: str
    line: LineNo
    dist: str
    qty: int
    price: float

    @classmethod
    def of(cls, inp: dict) -> Order:
        run_id, inst = base.ctxinfo(inp)
        return cls(inp, run_id, inst, inp["po"], inp["line"], inp.get("dist", "dk"), inp["qty"], inp["price"])

    @property
    def ref(self) -> str:
        return f"{self.po}-L{self.line:03d}-{self.dist}"

    @property
    def target(self) -> str:
        return rules.target(self.line, self.dist)

    @property
    def guard(self) -> bool:
        return bool(self.inp.get("guard"))

    @property
    def check(self) -> bool:
        return bool(self.inp.get("check"))

    def step(
        self, name: str, *, reason: str | None = None, status: str = "ok", ms: float | None = None, **facts: object
    ) -> None:
        trace.emit(self.run, self.inst, "step", name, line=self.line, reason=reason, status=status, ms=ms, **facts)

    def relate(self, name: str):  # noqa: ANN201  a context manager
        return trace.span(self.run, self.inst, "relate", name, line=self.line)

    def note(self, kind: str, text: str) -> None:
        rules.note(rules.db_for(self.run), kind, self.target, text, self.run, self.inst, self.line)

    def looked_up(self, when: str, done: dict | None) -> None:
        self.note("order.lookup", f"looked up{when}: {(done or {}).get('how', 'not found')}")

    def result(self, how: How, order_id: int | None = None, **more: object) -> dict:
        return {
            "line": self.line,
            "order_id": order_id,
            "how": how,
            "boot": trace.BOOT,
            "dist": self.dist,
            **more,
        }


@dataclass(frozen=True)
class Go:
    """The order may be sent: as which kind, and with which limits for the supplier to keep."""

    kind: str = "order.place"
    how: How = "sent"
    conditions: Mapping[str, object] | None = None
    expires: float | None = None  # when the approval runs out


class ApprovalRanOut(RuntimeError):
    """The approval would run out before the supplier can answer; the order was not sent."""


class AlreadyThere(RuntimeError):
    """An earlier send of this order landed while Stop held the next one; nothing more was sent."""

    def __init__(self, done: dict) -> None:
        super().__init__("an earlier send of this order landed")
        self.done = done


def place_order(ctx: object, inp: dict) -> dict:
    """Place one order line. With check=True (our way and whole-PO re-approval) it first
    asks Relate whether this line already has an order record; a record that is only
    half written ('sent', no result) means we do not know if the order went through,
    so we look it up at the distributor by PO number + line before sending anything."""
    o = Order.of(inp)
    # the baseline checks nothing
    with base.one_at_a_time(o.run, o.line, o.dist) if o.check else contextlib.nullcontext():
        return _place(o)


def _place(o: Order) -> dict:
    inp, said = o.inp, o.inp.get("after_check")
    if said == "found":  # the manager asked the supplier, who has it: never sent again
        return _confirmed_by_person(o)
    if said == "resend" and (done := _before_resend(o)):  # the supplier says it has nothing
        return done
    go = Go(how="sent_after_lookup" if said == "resend" else "sent")
    # Then, as for every send, Rulegate decides on the approval, and the budget and Stop are checked
    # again before anything goes out (time has passed since the first send).
    if o.check:
        allowed = _may_send(o, go)
        if isinstance(allowed, dict):
            return allowed
        go = allowed
        with o.relate("order_begin"):
            graph.order_begin(o.po, o.line, o.dist, o.ref, o.qty, o.price)
    base.kill_point(inp, f"before_send:{o.line}")
    if o.guard:  # recorded before it goes out: a send uses up the lookup, so a resend after a crash looks up again
        o.note(go.kind, f"sending {o.ref}")
    return _send(o, go)


def _confirmed_by_person(o: Order) -> dict:
    done = settle_unknown(o, "MUST_LOOKUP")
    if done:
        return done
    with o.relate("order_complete"):
        res = {"status": "confirmed_by_person", "order_id": None}
        graph.order_complete(o.po, o.line, o.dist, o.ref, res, o.qty, o.price, "confirmed_by_person")
    o.step("submit_order", how="confirmed_by_person")
    return o.result("confirmed_by_person")


def _before_resend(o: Order) -> dict | None:
    """One more lookup before an order the supplier says it does not have goes out again."""
    done = settle_unknown(o, "MUST_LOOKUP")
    if o.guard:
        o.looked_up(" after the manager's answer", done)
    if done:
        return done
    # The worker may have died after recording a timeout but before the engine
    # received the result. Replay that outcome instead of reusing the same answer.
    confirmation = o.inp.get("confirmation")
    if confirmation and any(t.get("confirmation") == confirmation for t in _unanswered(o)):
        return o.result("unknown", why="previous resend had no answer")
    return None


def _unanswered(o: Order) -> list[dict]:
    """This order's sends that were left open for the manager, from the trace."""
    return [
        t
        for t in trace.read(o.run)
        if t["kind"] == "step"
        and t["name"] == "submit_order"
        and t.get("how") == "unknown"
        and t.get("line") == o.line
        and t.get("dist") == o.dist
    ]


# --- may it be sent? -------------------------------------------------------------------------


def _may_send(o: Order, go: Go) -> dict | Go:
    """The result when nothing is to be sent, else how to send it."""
    with o.relate("order_get"):
        rec = graph.order_get(o.po, o.line, o.dist)
    if o.guard:  # Rulegate decides; the kill switch and the other breakers hold it if they must
        got = _ask_rules(o, cast("OrderRecord | None", rec))
        if isinstance(got, dict):
            return got
        return replace(got, how=got.how if go.how == "sent" else go.how)
    if rec and rec["status"] not in ("sent", "processing"):
        return {"line": o.line, "order_id": rec["order_id"], "how": "already_recorded", "boot": trace.BOOT}
    if rec:  # half written: request went out, result never recorded
        return settle_unknown(o, "MUST_LOOKUP") or Go(how="sent_after_lookup")
    return go


def _decide(o: Order, kind: str, why: str) -> dict:
    """Rulegate's decision, also kept in the run's graph, linked to the rule's line in
    policy/purchasing.md and the offer it was made on, so 'why' is one walk in Relate."""
    v = rules.check(rules.db_for(o.run), kind, o.target, why, o.run, o.inst, o.line)
    with o.relate("save_decision"):
        graph.save_decision(o.po, o.line, o.dist, v)
    return dict(v)


def _ask_rules(o: Order, rec: OrderRecord | None) -> dict | Go:
    """Rulegate's decision on this order, acted on: the result when nothing is to be sent (already
    confirmed, found by the lookup, refused, or back to the manager), else the order's kind."""
    with o.relate("approval_and_budget"):
        rc, budget = cast("Receipt | None", graph.receipt(o.po, o.line)), graph.budget(o.po, o.line, o.dist)
    safety.wait_while_stopped(o.run, o.inst, "order", o.line)
    if rules.expired(rc):
        o.note("approval.expired", "the approval ran out")
    kind, why = rules.order_kind(rc, o.dist, o.qty, o.price, rec)
    v, how = _decide(o, kind, why), cast(How, "sent")
    # A prior lookup can satisfy Rulegate even when a worker died before sending.
    # An old miss is never evidence that the supplier still has no order.
    needs_lookup = v["decision"] == "do_first" and "order.lookup" in v["first"]
    stale_lookup = kind == "order.resend" and v["decision"] == "allow" and o.inp.get("after_check") != "resend"
    if needs_lookup or stale_lookup:
        done = settle_unknown(o, "MUST_LOOKUP")
        o.looked_up("", done)
        if done:
            return done
        v, how = _decide(o, kind, why), "sent_after_lookup"
    if v["decision"] == "block":
        if rec and v["rules"] == ["never-order-twice"]:  # confirmed before: nothing to send
            row = {"line": o.line, "order_id": rec["order_id"], "how": "already_recorded", "boot": trace.BOOT}
            return {**row, "qty": rec.get("qty")}
        return _refused(o, why, v["rules"])
    if v["decision"] != "allow":  # the approval no longer covers it: back to the manager
        said = "; ".join(v["why"]) or "approval no longer covers it"
        return o.result("expired" if rules.expired(rc) else "reask", rules=v["rules"], why=said)
    over = safety.before_order(o.run, o.inst, o.line, o.qty, o.price, dict(budget))  # spend and order-rate breakers
    if over:  # over the approved spend: never sent, even after a Resume
        return o.result("refused", why=over, rules=["approved-spend"])
    if rules.expired(rc):  # a breaker may have held it until the approval ran out
        o.note("approval.expired", "the approval ran out while the order was held")
        why = "the approval ran out while the order was held"
        return o.result("expired", rules=["approval-before-order"], why=why)
    limit = rules.limit_of(rc, o.dist)
    most = limit["max_price"] if limit else o.price
    backorder_ok = bool(rc.get("backorder_ok")) if rc else False
    return Go(kind, how, {"max_unit_price": most, "backorder_ok": backorder_ok}, rc.get("expires") if rc else None)


def _refused(o: Order, why: str, broken: list[str]) -> dict:
    """Outside the approval: never sent, and the breaker holds the run."""
    facts = {"line": o.line, "dist": o.dist, "qty": o.qty, "unit_price": o.price, "rules": broken}
    safety.trip(o.run, o.inst, "outside_approval", f"line {o.line}: {why}", **facts)
    safety.wait_while_stopped(o.run, o.inst, "order", o.line)
    return o.result("refused", why=why, rules=broken)


# --- the send --------------------------------------------------------------------------------


def _still_allowed(o: Order, go: Go, sent_before: bool) -> None:
    """Before every try, the ones after a wait too: Stop is off, an earlier send did not land while it was
    on, and the approval outlasts the answer."""
    safety.wait_while_stopped(o.run, o.inst, "order", o.line)
    while sent_before and _held_since_lookup(o):
        if done := settle_unknown(o, "MUST_LOOKUP"):
            raise AlreadyThere(done)
        safety.wait_while_stopped(o.run, o.inst, "order", o.line)
    if go.expires is not None and time.time() + config.scaled(config.CLIENT_TIMEOUT_S) > go.expires:
        raise ApprovalRanOut


def _held_since_lookup(o: Order) -> bool:
    """Whether Stop held this order, here or at an earlier check, after it was last looked up."""
    for t in reversed(trace.read(o.run)):
        if t.get("line") == o.line and t["kind"] == "step" and t["name"] == "lookup_order" and t.get("dist") == o.dist:
            return False
        if t.get("line") == o.line and t["kind"] == "safety" and t["name"] == "released":
            return True
    return False


def _send(o: Order, go: Go) -> dict:
    body = {
        "po": o.po,
        "line": o.line,
        "customer_ref": o.ref,
        "mpn": BY_LINE[o.line].mpn,
        "qty": o.qty,
        "unit_price": o.price,
        "dist": o.dist,
        **(go.conditions or {}),
    }
    how, sends = go.how, None
    t = time.monotonic()
    while True:
        # Only the baseline, which checks nothing, resends a first timeout by itself.
        retry = not o.check and sends is None
        try:
            r = supplier.call(
                o.inp,
                "POST",
                "/orders",
                json=body,
                line=o.line,
                name="submit_order",
                retry_timeouts=retry,
                before_try=partial(_still_allowed, o, go, how != "sent") if o.guard else None,
            )
            res = supplier.answer(r, supplier.OrderAnswer)
        except ApprovalRanOut:
            o.note("approval.expired", "the approval ran out before the order went out")
            why = "the approval ran out before the order went out"
            return o.result("expired", rules=["approval-before-order"], why=why)
        except AlreadyThere as e:
            return e.done
        except httpx.HTTPStatusError as e:
            if not (o.guard and e.response.status_code == 409):
                raise
            return _changed_at_supplier(o, e.response)
        except (httpx.TimeoutException, supplier.BadAnswer):
            # The request went out and no answer we can read came back: it may still land. Never
            # resend blind; look it up first, the same way as after a crash.
            sends = max(_sends_without_answer(o), (sends or 0) + 1)
            if done := _after_no_answer(o, sends):
                return done
            how = "resent_after_timeout"
            continue
        return _placed(o, res, how, (time.monotonic() - t) * 1000)


def _placed(o: Order, res: dict, how: How, ms: float) -> dict:
    if o.guard:
        safety.sent(o.run)
    o.step("submit_order", ms=ms, order_id=res["order_id"], dist=o.dist, qty=o.qty, unit_price=o.price)
    base.kill_point(o.inp, f"after_send:{o.line}")
    with o.relate("order_complete"):
        graph.order_complete(o.po, o.line, o.dist, o.ref, res, o.qty, o.price, how)
        if o.guard:
            graph.link_order_decision(o.po, o.line, o.dist)
    more = {k: res[k] for k in ("backorder", "charged_unit_price")}
    return o.result(how, res["order_id"], **more)


def _changed_at_supplier(o: Order, r: httpx.Response) -> dict:
    """The supplier refused it: the price or stock moved after our last read. Nothing was
    ordered; the line goes back to the manager with the supplier's numbers."""
    got = r.json()
    price, stock = got.get("unit_price"), got.get("stock")
    o.step("submit_order", status="refused_by_supplier", unit_price=price, stock=stock)
    why = f"the supplier changed it before taking the order: USD {price} a piece, {stock} in stock"
    return o.result("reask", rules=["approval-before-order"], why=why)


def _sends_without_answer(o: Order) -> int:
    """Sends of this line that got no answer, the last one included, counted from the trace so a
    crash does not reset the count."""
    return sum(
        1
        for x in trace.read(o.run)
        if x["kind"] == "tool"
        and x["name"] == "submit_order"
        and x.get("line") == o.line
        and may_have_landed(x.get("status"))
    )


def _after_no_answer(o: Order, sends: int) -> dict | None:
    """What to do about a send with no answer; None lets the baseline send again."""
    done = settle_unknown(o, "MUST_LOOKUP")
    if o.guard:
        o.looked_up(" after a timeout", done)
    if done:
        return done
    if not o.guard:
        if sends > config.RESENDS_BEFORE_HOLD:  # no breaker in this way: give up
            raise RuntimeError(f"line {o.line}: {sends} sends got no answer and none landed")
        return None
    # Not found yet, but an order that got no answer can still land after the last lookup, and
    # this supplier has no idempotency key: a resend now could make two orders. Nothing more is
    # sent from here. The workflow sends the manager one card for this line (only this line
    # waits); after the answer place_order runs again with it (after_check).
    o.step("submit_order", dist=o.dist, how="unknown", sends=sends, confirmation=o.inp.get("confirmation"))
    # Successful GETs reset the transport breaker, but repeated unanswered
    # writes for this supplier and line still warrant an operator stop.
    misses = len(_unanswered(o))
    if misses == safety.MAX_SUPPLIER_ERRORS:
        safety.trip(o.run, o.inst, "supplier_errors", f"{misses} unanswered sends for {o.ref}", line=o.line)
    return o.result("unknown", why="sent, no answer, and the lookups found nothing")


# --- an order whose result we never saw --------------------------------------------------------


def receipt_conflict(rows: list[dict], expected: dict) -> str | None:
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


class _Lookup:
    """Lookups of one order at the supplier, numbered; any contradiction stops the line for a person."""

    def __init__(self, o: Order, reason: str) -> None:
        self.o, self.reason, self.attempt, self.processing_seen = o, reason, 0, False
        self.expected = {
            "customer_ref": o.ref,
            "line": o.line,
            "dist": o.dist,
            "mpn": BY_LINE[o.line].mpn,
            "qty": o.qty,
        }

    def _step(self, *, status: str = "ok", ms: float | None = None, **facts: object) -> None:
        self.o.step("lookup_order", reason=self.reason, status=status, ms=ms, dist=self.o.dist, **facts)

    def conflict(self, what: str, found: list[dict]) -> None:
        self._step(status="conflict", detail=what, found=len(found), order_ids=[x.get("order_id") for x in found])

    def once(self) -> list[dict]:
        o = self.o
        params = {"po": o.po, "line": o.line, "dist": o.dist}
        r = supplier.call(o.inp, "GET", "/orders", params=params, line=o.line, name="lookup_order")
        found = supplier.answer(r, supplier.LookupAnswer)["orders"]
        conflict = receipt_conflict(found, self.expected)
        if not found and self.processing_seen:
            conflict = "processing order disappeared"
        if conflict:
            self.conflict(conflict, found)
            raise RuntimeError(f"{o.ref}: {conflict}, manual reconciliation required")
        status, ids = [x["status"] for x in found], [x.get("order_id") for x in found]
        self._step(attempt=self.attempt, found=len(found), found_status=status, order_ids=ids)
        self.attempt += 1
        return found

    def until_settled(self) -> list[dict]:
        """Look again while the supplier is still processing it, a few times."""
        found: list[dict] = []
        for _ in range(config.PROCESSING_RECHECKS + 1):
            found = self.once()
            if not found or found[0]["status"] != "processing":
                break
            self.processing_seen = True
            time.sleep(config.scaled(config.PROCESSING_WAIT_S))
        return found


def settle_unknown(o: Order, reason: str) -> dict | None:
    """An order whose result we never saw: look it up by PO + line at the distributor.
    Found -> complete the record and send nothing. Still processing -> record as pending,
    never resend. Not found -> look again a few times (a late request can still land),
    and only then return None so the caller sends it."""
    look = _Lookup(o, reason)
    found: list[dict] = []
    waits = [0.0] + [config.scaled(config.CLIENT_TIMEOUT_S) * 2**k for k in range(config.LATE_LANDING_RECHECKS)]
    for wait in waits:
        time.sleep(wait)
        found = look.until_settled()
        if found:
            break
    if not found:
        _still_unrecorded(o, look)
        return None
    x = found[0]
    if x["status"] == "processing":  # still, after the re-checks: record as pending, never resend
        res = {"status": "processing", "order_id": -1}
        graph.order_complete(o.po, o.line, o.dist, o.ref, res, o.qty, o.price, "pending")
        return o.result("pending", -1)
    facts = {"line": o.line, "reason": "REPAIR", "tool_calls": 0}
    with trace.span(o.run, o.inst, "repair", "merge_half_record", **facts):
        graph.order_complete(o.po, o.line, o.dist, o.ref, x, x["qty"], x["unit_price"], "found_by_lookup")
    return o.result("found_by_lookup", x["order_id"], **{k: x[k] for k in ("backorder", "charged_unit_price")})


def _still_unrecorded(o: Order, look: _Lookup) -> None:
    """The supplier has no order. When our own record says it once confirmed one, a person looks. A record that
    a person confirmed is the exception while that same answer is given again (the worker died before the
    engine had the result): the supplier's book did not show the order the first time either."""
    if not o.check:
        return
    existing = graph.order_get(o.po, o.line, o.dist)
    if existing and existing["status"] == "confirmed_by_person" and o.inp.get("after_check") == "found":
        return
    if existing and existing["status"] != "sent":
        look.conflict("previously recorded order disappeared", [])
        raise RuntimeError(f"{o.ref}: {existing['status']} order disappeared, manual reconciliation required")
