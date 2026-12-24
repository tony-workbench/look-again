"""Activities up to the manager's approval: the parts list, the offers, the line matcher, the approval
package, the questions and the receipts."""

from __future__ import annotations

import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor
from typing import cast

from . import activities_base as base
from . import activities_status, config, graph, model, prompts, rules, safety, settings, supplier, trace
from .bom import BOM, BY_LINE
from .records import Decision, DeliveryRecord, InstanceId, LineNo, Offer, Receipt, RunId

MATCH_BATCH = 20  # lines in one question to the line matcher
BEFORE_APPROVAL = ("approval", "compare")  # nothing is decided on the status yet: it is read again before the order
READ_REASON = {"pre_order": "PRE_ORDER_READ", "after_decision": "CHANGED_LINE"}
OFFER_FIELDS = ("dist", "unit_price", "stock", "lead_weeks", "packaging", "moq", "status", "fingerprint")


def expand_bom(ctx: object, inp: dict) -> dict:
    run_id, inst = base.ctxinfo(inp)
    trace.emit(  # the words and the model this run starts with
        run_id,
        inst,
        "run",
        "prompts",
        prompt_version=prompts.PROMPT_VERSION,
        prompts=prompts.prompt_hashes(),
        model=settings.find("LA_MODEL") or model.STAND_IN,
        services=model.check_settings(),
    )
    with trace.span(run_id, inst, "relate", "save_bom"):
        graph.save_bom(inp["po"], run_id, inp["mode"], [b.to_dict() for b in BOM])
    with trace.span(run_id, inst, "relate", "quantities"):
        q = graph.quantities(inp["po"])  # BOM qty per bike x batch, computed in Cypher
    for row in q:  # what the line matcher and the approval package need beside the quantity
        b = BY_LINE[row["line"]]
        row.update(name=b.name, description=b.description, alt=b.alt)
    return {"lines": q, "boot": trace.BOOT}


def save_decision(run_id: RunId, inst: InstanceId, po: str, line: LineNo, dist: str, v: Decision) -> None:
    """Rulegate's decision also goes into the run's graph, linked to the rule's line in
    policy/purchasing.md and the offer it was made on, so 'why' is one walk in Relate."""
    with trace.span(run_id, inst, "relate", "save_decision", line=line):
        graph.save_decision(po, line, dist, v)


def read_offer(ctx: object, inp: dict) -> dict:
    run_id, inst = base.ctxinfo(inp)
    line, purpose = inp["line"], inp["purpose"]
    base.kill_point(inp, f"read:{line}")
    t = time.monotonic()
    r = supplier.call(
        inp,
        "GET",
        f"/products/{BY_LINE[line].mpn}",
        params={"dist": inp.get("dist", "dk"), "line": line},
        line=line,
        name=f"read_offer:{purpose}",
    )
    offer = supplier.answer(r, supplier.OfferAnswer)
    read = {k: offer[k] for k in OFFER_FIELDS}
    if purpose not in BEFORE_APPROVAL:
        read = activities_status.with_life(inp, line, BY_LINE[line].mpn, read)
    trace.emit(  # what was read is recorded, so the replay check can decide again
        run_id,
        inst,
        "step",
        f"read_offer:{purpose}",
        line=line,
        reason=READ_REASON.get(purpose),
        ms=(time.monotonic() - t) * 1000,
        offer=read,
    )
    seq = time.time_ns() // 1000  # microseconds: orders the reads of one line at one supplier
    with trace.span(run_id, inst, "relate", "save_offer", line=line):
        graph.save_offer(inp["po"], line, offer["dist"], offer, purpose, seq)
    out = {**read, "line": line, "boot": trace.BOOT, "seq": seq}
    if inp.get("guard") and purpose == "pre_order":
        # What moved since the approval goes into Rulegate's history; Rulegate then says whether the
        # approval still covers ordering this line now (policy/purchasing.md).
        gate = rules.before_ordering(rules.db_for(run_id), inp["receipt"], cast(Offer, out), run_id, inst, line)
        save_decision(run_id, inst, inp["po"], line, offer["dist"], gate)
        out["gate"] = gate
    return out


def _reasons(lines: list[dict], answer: dict) -> tuple[dict[int, str], list[int]]:
    """The reason shown for each line. Rule 7 picks the supplier, not the model: when the model meant
    another one, its reason is about the wrong offer, so code's own reason takes its place."""
    said = {a["line"]: a for a in answer.get("lines", [])}
    weeks = rules.RULESET["limits"]["need_within_weeks"]
    reasons, overruled = {}, []
    for x in lines:
        a = said.get(x["line"])
        if a is None:
            continue
        reasons[x["line"]] = a.get("why", "")
        pick = rules.pick_offer(x["offers"], x["qty"], weeks) if x.get("offers") else None
        if pick and a.get("dist") != pick["dist"]:
            overruled.append(x["line"])
            reasons[x["line"]] = model.plain_reason(x, pick)
    return reasons, overruled


def _match(inp: dict, lines: list[dict], **facts: object) -> dict[int, str]:
    """The line matcher's task for some lines."""
    meant: dict = {}

    def ask() -> tuple[dict, dict]:
        answer, usage = model.match_lines(lines)
        meant["reasons"], overruled = _reasons(lines, answer)
        return answer, {**usage, "overruled": overruled} if overruled else usage

    base.ask_model(inp, "match_lines", ask, facts={"lines": [x["line"] for x in lines], **facts})
    return meant["reasons"]


def match_batch(ctx: object, inp: dict) -> dict:
    """The line matcher's task for one batch of up to 20 lines: one Dapr activity each, so a batch
    that finished is kept in the workflow history and never asked again, and a kill redoes only
    the batch it cut off."""
    base.kill_point(inp, f"model:match:{inp['batch']}")
    return {"reasons": _match(inp, inp["lines"], batch=inp["batch"]), "boot": trace.BOOT}


def draft_po(ctx: object, inp: dict) -> dict:
    """Model call 1 on the workflow code from before match_batch (an instance started on it replays
    it): match lines to offers with one-line reasons, in batches of 20 sent at once."""
    lines = inp["lines"]
    batches = [lines[i : i + MATCH_BATCH] for i in range(0, len(lines), MATCH_BATCH)]
    with ThreadPoolExecutor(max_workers=config.MODEL_PARALLEL) as pool:
        parts = list(pool.map(lambda some: _match(inp, some), batches))
    return {"reasons": {n: why for part in parts for n, why in part.items()}, "boot": trace.BOOT}


def request_approval(ctx: object, inp: dict) -> dict:
    run_id, inst = base.ctxinfo(inp)
    with trace.span(run_id, inst, "relate", "ask_create", ask=inp["event"], lines_n=len(inp["lines"])):
        graph.ask_create(
            f"{inst}:{inp['event']}",
            inst,
            inp["event"],
            inp["po"],
            inp["lines"],
            inp["kind"],
            inp.get("card", {}),
            inp.get("level", "manager"),
        )
    return {"boot": trace.BOOT}


RECEIPT_SHOWN = (
    *("line", "unit_price", "qty", "ppv", "packaging", "moq", "decision", "limits", "expires"),
    *("approvers", "authority", "extra_usd", "po_total"),
)
RECEIPT_ALSO = ("dist", "need")  # only on an approval that names them


def _note_approval(run_id: RunId, inst: InstanceId, inp: dict) -> None:
    """The approval goes into Rulegate's history: the PO's covers every line, an answer its line."""
    db = rules.db_for(run_id)
    if inp["version"] == 1:
        rules.note(db, "approve", rules.target(), f"{inp['approver']} approved the PO", run_id, inst)
        return
    for r in inp["receipts"]:
        text = f"{inp['approver']}: {r.get('decision')}"
        rules.note(db, "approve", rules.target(r["line"]), text, run_id, inst, r["line"])


def _scoped(r: dict, until: float, approvers: list | None, po_total: float | None) -> dict:
    out = {k: v for k, v in r.items() if k != "decision_orders"}
    out |= {"limits": json.dumps(rules.limits_for(cast("Receipt", r))), "expires": until}
    if approvers is not None:
        authority = rules.authority(approvers, r.get("extra_usd") or 0.0, po_total)
        out |= {"approvers": approvers, "po_total": po_total, "authority": authority}
    return out


def record_receipts(ctx: object, inp: dict) -> dict:
    """Each receipt is a scoped approval: which supplier, how many pieces, at most what unit
    price, and until when (safety.GRANT_TTL_S, scaled like the manager's timers)."""
    run_id, inst = base.ctxinfo(inp)
    until = time.time() + config.human(safety.GRANT_TTL_S)
    approvers = inp.get("approvers")  # who signed (rule 8); None on the code from before it
    if inp.get("guard"):
        _note_approval(run_id, inst, inp)
    receipts = [_scoped(r, until, approvers, inp.get("po_total")) for r in inp["receipts"]]
    shown = [{k: r.get(k) for k in RECEIPT_SHOWN} | {k: r[k] for k in RECEIPT_ALSO if k in r} for r in receipts]
    with trace.span(run_id, inst, "relate", "save_receipts", version=inp["version"], n=len(shown), receipts=shown):
        graph.save_receipts(inp["po"], receipts, inp["version"], inp["approver"])
    return {"boot": trace.BOOT}


def receipts_for(ctx: object, inp: dict) -> dict:
    """Relate query: newest receipt per line (the first thing read back after a restart)."""
    run_id, inst = base.ctxinfo(inp)
    with trace.span(run_id, inst, "relate", "receipts"):
        rc = graph.receipts(inp["po"])
    return {"receipts": {str(k): v for k, v in rc.items()}, "boot": trace.BOOT}


def _priced(o: dict, need: int) -> dict:
    out = {k: o[k] for k in ("dist", "unit_price", "stock", "lead_weeks")} | {
        "total_usd": round(rules.full_cost(o, need), 2)
    }
    pieces = rules.order_qty(o, need)
    return {**out, "min_order": pieces} if pieces > need else out


def _package_row(x: dict, reasons: dict, weeks: int, full: bool) -> dict:
    """One line of the approval package: the offer rule 7 picks, the pieces to order there (`qty`, more than
    the `need` when the supplier's minimum order is), and what the others would cost."""
    offers, need = x["offers"], x["qty"]
    if not full:  # a run from before minimum orders counted: it orders at the unit price's pick, as many as needed
        offers = [{**o, "moq": 1} for o in offers]
    chosen = rules.pick_offer(offers, need, weeks)
    others = [
        {**_priced(o, need), "more_usd": round(rules.full_cost(o, need) - rules.full_cost(chosen, need), 2)}
        for o in offers
        if o is not chosen
    ]
    return {
        "line": x["line"],
        "part": x.get("part"),
        "qty": rules.order_qty(chosen, need),
        "need": need,
        "why": reasons.get(str(x["line"])) or reasons.get(x["line"]),
        "sole_source": len(offers) == 1,
        "chosen": _priced(chosen, need),
        "compared": others,
    }


def _records(po: str, dists: list[str]) -> dict[str, DeliveryRecord]:
    rec = {d: graph.supplier_record(d, po) for d in dists}
    for r in rec.values():
        r["on_time_pct"] = round(100 * r["on_time"] / r["deliveries"], 1) if r["deliveries"] else None
    return rec


def approval_package(ctx: object, inp: dict) -> dict:
    """What the manager approves the PO on (A): for every line the offer chosen under rule 7, the
    offers it was compared with, the line matcher's reason, whether it is the only approved source,
    and each supplier's delivery record from Relate. Built once as an activity, so after a crash
    the manager still sees the same package (Dapr keeps its result), and saved in Relate by its
    hash, which every approval of the PO names."""
    run_id, inst = base.ctxinfo(inp)
    weeks = rules.RULESET["limits"]["need_within_weeks"]
    out = [_package_row(x, inp["reasons"], weeks, bool(inp.get("full_cost"))) for x in inp["lines"]]
    with trace.span(run_id, inst, "relate", "supplier_records"):
        rec = _records(inp["po"], sorted({o["dist"] for x in inp["lines"] for o in x["offers"]}))
    compared = [r for r in out if r["compared"]]
    summary = {
        "lines": len(out),
        "total_usd": round(sum(r["chosen"]["total_usd"] for r in out), 2),
        "compared_lines": len(compared),
        "sole_source_lines": sum(1 for r in out if r["sole_source"]),
        "saved_vs_next_offer_usd": round(sum(min(c["more_usd"] for c in r["compared"]) for r in compared), 2),
        "chosen_not_primary": [r["line"] for r in out if r["chosen"]["dist"] != "dk"],
        "suppliers": rec,
    }
    body = json.dumps({"summary": summary, "lines": out}, sort_keys=True, default=str)
    h = hashlib.sha256(body.encode()).hexdigest()[:16]
    with trace.span(run_id, inst, "relate", "save_package", package=h):
        graph.save_package(inp["po"], h, summary, out)
    shown = ("lines", "total_usd", "compared_lines", "sole_source_lines", "saved_vs_next_offer_usd")
    trace.emit(run_id, inst, "step", "approval_package", package=h, **{k: summary[k] for k in shown})
    return {"hash": h, "summary": summary, "lines": out, "boot": trace.BOOT}
