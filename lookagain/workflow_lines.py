"""One order line that waits for a person, each its own child workflow, so the rest of the PO goes on:
a line that changed after its approval, and an order whose answer never came."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta

import dapr.ext.workflow as wf

from . import activities as A
from . import config, lifecycle
from .activities_cards import ask_housekeeping, write_card
from .workflow_base import MANAGER, Flow, Steps, workflow

NOT_SENT = ("refused", "expired", "reask")
MAX_ASKS = 3  # times one line goes back to the manager when it moves again


@workflow("confirm_order")
def confirm_order(ctx: wf.DaprWorkflowContext, inp: dict) -> Steps[dict]:
    """One line whose order may or may not have reached the supplier: only this line waits for the
    manager's answer; the rest of the PO goes on."""
    flow = Flow(ctx, inp)
    order = {k: inp[k] for k in ("line", "dist", "qty", "price")}
    res = yield from flow.check_with_supplier(order, True, inp["res"])
    return {
        "line": inp["line"],
        "decision": "checked_with_supplier",
        "how": res["how"],
        "orders": [{"dist": inp["dist"], "qty": inp["qty"], "order_id": res.get("order_id"), "how": res["how"]}],
    }


def _wait_first_version(flow: Flow, n: int) -> Steps[dict | None]:
    """The wait of instances started before questions went to a deputy."""
    ctx = flow.ctx
    ev = ctx.wait_for_external_event("decision")
    t1 = ctx.create_timer(timedelta(seconds=config.human(config.REMIND_AFTER_S)))
    if (yield wf.when_any([ev, t1])) is not ev:
        yield flow.act(ask_housekeeping, what="remind", line=n)
        t2 = ctx.create_timer(timedelta(seconds=config.human(config.EXPIRE_AFTER_S - config.REMIND_AFTER_S)))
        if (yield wf.when_any([ev, t2])) is not ev:
            yield flow.act(ask_housekeeping, what="expire", line=n, ask_id=f"{flow.id}:decision")
            return None
    return ev.get_result()


def _ask_again(flow: Flow, **changed: object) -> Steps[dict]:
    """The line moved again: the same question once more, as a new child workflow."""
    attempt = flow.inp["attempt"] + 1
    again = {**flow.inp, **changed, "attempt": attempt}
    return (yield flow.ctx.call_child_workflow(ask_line, input=again, instance_id=f"{flow.id}-a{attempt}"))


def _ask_about_the_rest(flow: Flow, o: dict, placed: list[dict], why: str, signed: list[str]) -> Steps[dict]:
    """One of the line's two orders is placed, the other supplier changed its offer: only the rest is asked about."""
    inp, rc = flow.inp, flow.inp["receipt"]
    got = sum(p["qty"] for p in placed) - sum(p["qty"] for p in inp.get("placed") or [])
    read = {**flow.base, "line": inp["line"], "purpose": "after_decision", "dist": o["dist"]}
    offer = yield flow.ctx.call_activity(A.read_offer, input=read, retry_policy=flow.retry)
    need = max(1, (rc.get("need") or rc["qty"]) - got)
    rest = {**rc, "qty": max(1, rc["qty"] - got), "need": need}
    return (yield from _ask_again(flow, why=why, offer=offer, receipt=rest, placed=placed, signed=signed))


@workflow("ask_line")
def ask_line(ctx: wf.DaprWorkflowContext, inp: dict) -> Steps[dict]:
    """One changed line: write the card, wait for the manager (reminder, expiry), re-read
    once after the answer, then place exactly what was chosen."""
    flow = Flow(ctx, inp)
    n, rc, off = inp["line"], inp["receipt"], inp["offer"]
    before = inp.get("placed") or []  # ordered on an earlier answer for this line
    more = {"placed": before} if before else {}
    c = yield flow.act(write_card, line=n, receipt=rc, offer=off, why=inp.get("why"), gate=inp.get("gate"), **more)
    flow.note("write_card", c, n)
    if flow.feats["escalation"]:
        ans = yield from flow.wait("decision", escalate=MANAGER, line=n)
    else:
        ans = yield from _wait_first_version(flow, n)
    if ans is None:
        return {"line": n, "decision": "expired", "orders": before}
    choice = next(o for o in c["card"]["options_full"] if o["id"] == ans["option"])
    signed = [ans.get("by") or MANAGER]
    if flow.feats["escalation"] and choice["orders"] and choice["extra_usd"] > config.LINE_DIRECTOR_LIMIT:
        if ended := (yield from flow.countersigned(n, choice, signed)):
            return {"line": n, "decision": ended, "orders": before}
    if choice["orders"] and inp["attempt"] < MAX_ASKS:
        where = {"dist": off["dist"]} if rc.get("dist") or before else {}
        again = yield ctx.call_activity(
            A.read_offer, input={**flow.base, "line": n, "purpose": "after_decision", **where}, retry_policy=flow.retry
        )
        ended = flow.feats["status-after-answer"] and lifecycle.moved(off, again)  # not part of the fingerprint
        if again["fingerprint"] != off["fingerprint"] or ended:
            return (yield from _ask_again(flow, offer=again))
    if (
        before and not choice["orders"]
    ):  # nothing more is bought: who signed for what is ordered, and its extra money, stay
        signed = [*inp["signed"], *(x for x in signed if x not in inp["signed"])]
        spent = sum(p["qty"] * (p["unit_price"] - rc["unit_price"]) for p in before)
        choice = {**choice, "extra_usd": round(spent, 2)}
    # The answer is recorded first: it is the approval the orders below are checked against.
    yield flow.act(
        A.record_receipts,
        version=inp["attempt"] + 1,
        approver="purchasing manager (line)",
        **({"approvers": signed} if flow.feats["escalation"] else {}),
        receipts=[decided_receipt(rc, choice, before)],
    )
    return (yield from _place_chosen(flow, choice, signed))


def decided_receipt(rc: dict, choice: dict, before: Sequence[dict] = ()) -> dict:
    """The line's approval after the manager's answer: exactly what the chosen option orders, beside what an
    earlier answer for the line ordered (`before`)."""
    orders = [*({k: p[k] for k in ("dist", "qty", "unit_price")} for p in before), *choice["orders"]]
    return {
        **rc,
        "decision": choice["id"],
        "extra_usd": choice["extra_usd"],
        "decision_orders": orders,
        "decision_dists": [o["dist"] for o in orders],
        "backorder_ok": bool(choice.get("backorder_ok")),
        "approved_total": round(sum(o["qty"] * o["unit_price"] for o in orders), 6),
    }


def _place_chosen(flow: Flow, choice: dict, signed: list[str]) -> Steps[dict]:
    n, inp = flow.inp["line"], flow.inp
    check = inp["mode"] in ("look_again", "reapprove")
    placed = list(inp.get("placed") or [])
    for o in choice["orders"]:
        order = {"line": n, "dist": o["dist"], "qty": o["qty"], "price": o["unit_price"]}
        res = yield flow.act(A.place_order, **order, check=check)
        if res["how"] == "unknown":  # this line is already its own workflow: wait for the manager here
            res = yield from flow.check_with_supplier(order, check, res)
        if res["how"] in ("expired", "reask") and inp["attempt"] < MAX_ASKS:  # Rulegate: no longer covered, ask again
            in_already = [p for p in placed if p["how"] not in NOT_SENT]
            if in_already and flow.feats["full-cost"]:
                return (yield from _ask_about_the_rest(flow, o, in_already, res["how"], signed))
            return (yield from _ask_again(flow, why=res["how"]))
        qty = {"qty": res["qty"]} if res.get("qty") is not None else {}  # already confirmed: what it was for
        placed.append({**o, "order_id": res["order_id"], "how": res["how"], **qty})
    refused = [p for p in placed if p["how"] in NOT_SENT]
    if refused:  # never sent; reported, not counted as ordered
        sent = [p for p in placed if p["how"] not in NOT_SENT]
        rest = {"orders": sent, "refused": refused, "extra_usd": choice["extra_usd"]}
        return {"line": n, "decision": "refused", **rest}
    return {"line": n, "decision": choice["id"], "orders": placed, "extra_usd": choice["extra_usd"]}
