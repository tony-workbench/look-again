"""After the orders are in (rule 9): follow the deliveries until the build can start, and ask the
manager about each part that would arrive too late."""

from __future__ import annotations

from datetime import timedelta

import dapr.ext.workflow as wf

from . import activities as A
from . import config
from .activities_cards import unknown_card
from .workflow_base import MANAGER, Flow, Steps, workflow


@workflow("clear_to_build")
def clear_to_build(ctx: wf.DaprWorkflowContext, inp: dict) -> Steps[dict | None]:
    """B: once a week (a durable timer), look at every delivery of the PO. A part that will arrive
    after production starts goes to the manager as its own child workflow (rule 9). When nothing
    is still to come, the build is clear to start. Each week ends with continue-as-new, so the
    instance's history stays one week long however many weeks the parts take."""
    flow = Flow(ctx, inp)
    week = {**flow.base, "week": inp["week"]}
    st = yield ctx.call_activity(A.delivery_status, input=week, retry_policy=flow.retry)
    flow.note("delivery_status", st)
    replans = dict(inp["replans"])
    new = [n for n in st["late"] if str(n) not in replans]
    flow.status(
        phase="tracking",
        week=inp["week"],
        **{k: st[k] for k in ("week_now", "start_week", "late", "bikes_buildable")},
        replans=len(replans) + len(new),
    )
    if new:  # each late part is its own question, asked at the same time
        got = yield wf.when_all(
            [
                ctx.call_child_workflow(
                    replan_line,
                    input={**flow.base, "status": st["lines"][str(n)], "start_week": st["start_week"]},
                    instance_id=f"{flow.id}-R{n:03d}",
                )
                for n in new
            ]
        )
        for g in got:
            replans[str(g["line"])] = g
    if st["done"] or inp["week"] >= config.MAX_TRACK_WEEKS:
        out = _build(st, inp["week"], replans)
        shown = {k: out[k] for k in ("week_now", "start_week", "bikes_buildable")}
        flow.status(phase="clear_to_build" if st["done"] else "gave_up", **shown)
        return out
    yield ctx.create_timer(timedelta(seconds=config.WEEK_S))
    ctx.continue_as_new({**inp, "week": inp["week"] + 1, "replans": replans})
    return None


def _build(st: dict, week: int, replans: dict) -> dict:
    starts = [g.get("start_week") for g in replans.values() if g.get("start_week")]
    return {
        "clear_to_build": st["done"],
        "week_now": st["week_now"],
        "weeks_checked": week + 1,
        "parts_in_by_week": st["parts_in_by_week"],
        # production starts when the last part is in, if that is later than planned
        "start_week_planned": st["start_week"],
        "start_week": max([st["start_week"], *starts, st["parts_in_by_week"]]),
        "bikes_buildable": st["bikes_buildable"],
        "missing": st["missing"],
        "replans": replans,
    }


@workflow("replan_line")
def replan_line(ctx: wf.DaprWorkflowContext, inp: dict) -> Steps[dict]:
    """One late part (rule 9): the card writer's card, the manager's answer (reminder, deputy, expiry),
    the director too above USD 2,000 (rule 8), then the expedite, looked up before it is paid."""
    flow = Flow(ctx, inp)
    x, n = inp["status"], inp["status"]["line"]
    c = yield flow.act(A.replan_card, status=x, start_week=inp["start_week"])
    flow.note("replan_card", c, n)
    ans = yield from flow.wait("replan", escalate=MANAGER, line=n)
    if ans is None:
        return {"line": n, "decision": "expired"}
    choice = next(o for o in c["card"]["options_full"] if o["id"] == ans["option"])
    signed = [ans.get("by") or MANAGER]
    if choice["extra_usd"] > config.LINE_DIRECTOR_LIMIT:
        if ended := (yield from flow.countersigned(n, choice, signed)):
            return {"line": n, "decision": ended}
    rr = yield flow.act(A.record_replan, line=n, choice=choice, approvers=signed)
    out = {"line": n, "decision": choice["id"], "approvers": signed, "extra_usd": choice["extra_usd"]}
    if choice["id"] == "start_later":
        out["start_week"] = choice["start_week"]
    elif rr["authority"] == "ok":
        out["expedite"] = yield from _expedite(flow, n, x["orders"], choice["fee_per_unit"])
    return out


def _expedite(flow: Flow, n: int, orders: list[dict], fee: float) -> Steps[list[dict]]:
    """Pay for it. For an expedite that is not certain, the manager checks with the supplier; the step then runs
    for that order only, so an order that is settled is never sent through it again."""
    e = yield flow.act(A.expedite_order, line=n, orders=orders, fee_per_unit=fee)
    settled = {o["order_id"]: o for o in e["orders"]}
    said: dict[str, str] = {}
    asked: dict[str, str] = {}  # which question each answer belongs to, so an answer pays at most once
    for attempt in range(3):
        unknown = [o for o in settled.values() if o["how"] == "unknown"]
        if not unknown:
            break
        for o in unknown:
            ev = f"unknown_exp_{o['order_id']}_{attempt}"
            paid = {"recorded_usd": o["recorded_usd"]} if "recorded_usd" in o else {}
            yield flow.act(unknown_card, line=n, event=ev, what="expedite", **paid)
            got = yield from flow.wait(ev, escalate=MANAGER, line=n)
            asked[str(o["order_id"])] = ev
            said[str(o["order_id"])] = (got or {}).get("option", "expired")  # no answer: nothing more is paid
        open_ = [o for o in orders if settled.get(o["order_id"], {}).get("how") == "unknown"]
        pay = {"line": n, "orders": open_, "fee_per_unit": fee, "after_check": said, "confirmation": asked}
        e = yield flow.act(A.expedite_order, **pay)
        settled |= {o["order_id"]: o for o in e["orders"]}
    e = {**e, "orders": list(settled.values())}
    flow.note("expedite_order", e, n)
    return e["orders"]
