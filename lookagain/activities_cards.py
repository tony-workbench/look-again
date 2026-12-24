"""Activities that put a question to a person: a line that changed, a price confirmed too high, an
order with no answer, a part that will be late. Code writes the options; the model words the card."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence

from . import activities_base as base
from . import activities_status, graph, lifecycle, memory, model, rules, supplier, trace
from .bom import BY_LINE
from .log import error_code, log
from .records import SUPPLIER_NAMES, LineNo, Offer, Option, Receipt
from .text_numbers import known_packaging

LAST_READS = 3  # reads of the line's offer the card writer gets as history


def supplier_name(dist: str) -> str:
    return SUPPLIER_NAMES.get(dist, dist)


# --- a line that changed after its approval ----------------------------------------------------


def _at_least(offer: Mapping, need: int) -> str:
    """Said after a quantity when the supplier's minimum order makes it larger than what is needed."""
    return f" (the minimum order there; {need} are needed)" if rules.order_qty(offer, need) > need else ""


def _its_status(offer: Offer) -> str:
    """Said after another supplier's offer when the part's status there is not plainly normal."""
    life = lifecycle.of(offer)
    return f" (its status there: {life.shown})" if life and life.kind != "normal" else ""


def _split(off: Offer, other: Offer, need: int, approved_usd: float) -> Option:
    left = need - off["stock"]
    short = rules.order_qty(other, left)
    cost = off["stock"] * off["unit_price"] + short * other["unit_price"]
    return {
        "id": "split",
        "orders": [
            {"dist": off["dist"], "qty": off["stock"], "unit_price": off["unit_price"]},
            {"dist": other["dist"], "qty": short, "unit_price": other["unit_price"]},
        ],
        "extra_usd": round(cost - approved_usd, 2),
        "on_time": True,
        "text": f"Buy {off['stock']} from {supplier_name(off['dist'])} and {short} from "
        f"{supplier_name(other['dist'])}{_at_least(other, left)} (USD {other['unit_price']}){_its_status(other)}: "
        f"line total USD {cost:.2f}, "
        f"USD {cost - approved_usd:.2f} over approval.",
    }


def _all_from(option_id: str, off: Offer, qty: int, approved_usd: float, text: str) -> Option:
    return {
        "id": option_id,
        "orders": [{"dist": off["dist"], "qty": qty, "unit_price": off["unit_price"]}],
        "extra_usd": round(qty * off["unit_price"] - approved_usd, 2),
        "on_time": True,
        "text": text,
    }


def _all_elsewhere(need: int, approved_usd: float, others: Sequence[Offer]) -> list[Option]:
    """Everything from another supplier that has it in stock now, in the pieces it takes an order for."""
    out = []
    for o in others:
        pieces = rules.order_qty(o, need)
        if o["stock"] >= pieces:
            text = f"Buy all {pieces} from {supplier_name(o['dist'])}{_at_least(o, need)} (USD {o['unit_price']}){_its_status(o)}."
            out.append(_all_from(f"alt_{o['dist']}", o, pieces, approved_usd, text))
    return out


def _short_options(need: int, approved_usd: float, off: Offer, others: Sequence[Offer]) -> list[Option]:
    pieces, stock, first = rules.order_qty(off, need), off["stock"], []
    if (off.get("moq") or 1) <= stock < need:  # what is there can be ordered, the rest comes from another
        first = [_split(off, o, need, approved_usd) for o in others if o["stock"] >= rules.order_qty(o, need - stock)]
    else:  # the supplier takes no order as small as its stock
        first = _all_elsewhere(need, approved_usd, others)
    life = lifecycle.of(off)
    if life and life.kind == "ended":  # pieces that are not there now may never be made
        return first
    until = f"{off['lead_weeks']} weeks" if off["lead_weeks"] else "with no delivery date given"
    wait = f"Buy {stock} from {supplier_name(off['dist'])}, the other {pieces - stock} wait {until}."
    if pieces > need:
        cost = f"USD {rules.full_cost(off, need):.2f} in all"
        wait += f" Together {pieces}, the minimum order there; {need} are needed; {cost}."
    if life and life.kind == "unknown":
        wait += " The supplier's status is not clear: ask first whether the rest will still come."
    late = _all_from("wait", off, pieces, approved_usd, wait)
    enough = stock >= need  # what the build needs is there now; only the pieces to spare come later
    return [*first, {**late, "on_time": enough, "backorder_ok": True}]


def _price_options(
    qty: int, need: int, approved: float, rc: Receipt, off: Offer, others: Sequence[Offer]
) -> list[Option]:
    pieces = rules.order_qty(off, need)
    accept = f"Accept the new price USD {off['unit_price']} (was USD {rc['unit_price']})."
    if pieces != qty:
        accept += f" {_pieces(off, need)}"
    return [_all_from("accept", off, pieces, approved, accept), *_all_elsewhere(need, approved, others)]


def _pieces(off: Offer, need: int) -> str:
    """The pieces and the total of an order that is not for as many as were approved."""
    pieces = rules.order_qty(off, need)
    return f"Order {pieces} pieces{_at_least(off, need)}, USD {rules.full_cost(off, need):.2f} in all."


def _again_option(qty: int, need: int, approved: float, rc: Receipt, off: Offer, expired: bool) -> Option:
    """Packaging, MOQ or end-of-life changed, or the approval expired."""
    pieces, price, life = rules.order_qty(off, need), off["unit_price"], lifecycle.of(off) or lifecycle.UNKNOWN
    gone = (  # a change read earlier that is gone again now
        off["packaging"] == rc.get("packaging", off["packaging"])
        and off["moq"] == rc.get("moq", off["moq"])
        and life.kind in ("normal", "nrnd")
    )
    if expired:
        text = f"Approve again: {pieces} at USD {price} (the approval expired before it was ordered)."
    elif gone:
        text = f"Order as approved: {pieces} at USD {price} (the change read earlier is gone now)."
    else:
        text = f"Accept: {known_packaging(off['packaging'])}, MOQ {off['moq']}, status {life.shown}."
    if pieces != qty:
        text += f" {_pieces(off, need)}"
    return _all_from("accept", off, pieces, approved, text)


def card_options(
    qty: int, rc: Receipt, off: Offer, alt_offers: Sequence[Offer], expired: bool = False, spent: float = 0.0
) -> list[Option]:
    """The options on a changed line's card (a rest of it: `need` in the approval). Code writes them (orders, quantities, prices); the
    model only words the card around them. `qty` was approved; every order has at least the supplier's minimum. `spent` is what the part of the
    line ordered already cost over its approval: the extra of a line is counted for the whole line (rule 8)."""
    need, approved = rc.get("need") or qty, qty * rc["unit_price"] - spent
    if rules.order_qty(off, need) > off["stock"]:
        options = _short_options(need, approved, off, alt_offers)
    elif rules.above_variance(off["unit_price"], rc):
        options = _price_options(qty, need, approved, rc, off, alt_offers)
    else:
        options = [_again_option(qty, need, approved, rc, off, expired)]
    skip = "Do not buy this line for now (this batch cannot be finished)."
    return [*options, {"id": "skip", "orders": [], "extra_usd": 0, "on_time": False, "text": skip}]


def _other_offers(inp: dict, line: LineNo, dist: str) -> list[Offer]:
    """The same part at the other approved suppliers (Relate knows them), read now."""
    run_id, inst = base.ctxinfo(inp)
    with trace.span(run_id, inst, "relate", "alternates", line=line):
        alts = graph.alternates(inp["po"], line, dist)
    out = []
    for a in alts:
        params = {"dist": a["dist"], "line": line}
        r = supplier.call(inp, "GET", f"/products/{a['mpn']}", params=params, line=line, name="read_offer:alternate")
        offer = supplier.answer(r, supplier.OfferAnswer)
        read = {k: offer[k] for k in ("dist", "unit_price", "stock", "lead_weeks", "moq")}
        trace.emit(run_id, inst, "step", "read_offer:alternate", line=line, reason="CHANGED_LINE", offer=read)
        out.append(activities_status.with_life(inp, line, a["mpn"], offer))
    return out


def _history(inp: dict, line: int, seq: int | None) -> dict | None:
    """Context for the model's card: this line's approvals and last reads, which this code reads through
    Relate's read-only MCP server and puts in the prompt. The model itself has no tools; the read-only
    server means this path cannot change a record either. None when it cannot be read: the card is
    still written, and its prompt says the history is missing."""
    run_id, inst = base.ctxinfo(inp)
    with trace.span(run_id, inst, "relate", "mcp_read_why", line=line) as h:
        try:
            with trace.for_instance(inst, inp.get("po")):
                w = memory.shared().why(inp["po"], line, min_seq=seq) or {}
        except Exception as e:  # noqa: BLE001  the MCP server is optional
            h["via"] = f"unavailable:{type(e).__name__}"
            log("card_without_history", "warning", run=run_id, instance=inst, line=line, code=error_code(e))
            return None
        h["via"] = "mcp"
        return {"approvals": w.get("approvals", []), "reads": w.get("reads", [])[-LAST_READS:]}


def write_card(ctx: object, inp: dict) -> dict:
    """Model call 2: one changed line becomes one ask card with two or three options.
    Alternate sources come from Relate (same part, other authorized distributors)."""
    run_id, inst = base.ctxinfo(inp)
    line, rc, off = inp["line"], inp["receipt"], inp["offer"]
    qty, expired = rc["qty"], inp.get("why") == "expired"
    placed = inp.get("placed") or []  # what an earlier answer for this line already ordered
    others = [o for o in _other_offers(inp, line, off["dist"]) if o["dist"] not in {p["dist"] for p in placed}]
    spent = sum(p["qty"] * (p["unit_price"] - rc["unit_price"]) for p in placed)
    options = card_options(qty, rc, off, others, expired, spent)
    if placed:
        options[-1]["text"] = f"Do not buy the other {rc.get('need') or qty} for now (this batch cannot be finished)."
    history = _history(inp, line, off.get("seq"))
    about = {"line": line, "mpn": BY_LINE[line].mpn, "qty": qty}
    if placed:
        about["ordered_already"] = [
            {"supplier": supplier_name(p["dist"]), "qty": p["qty"], "confirmed": p["how"] != "unknown_expired"}
            for p in placed
        ]
    if expired:
        about["why"] = "the approval expired"
    card, _ = base.ask_model(
        inp,
        "ask_card",
        lambda: model.ask_card(about, rc, off, options, history),
        line=line,
        facts={"reason": "CHANGED_LINE"},
    )
    card["options_full"] = options
    if inp.get("gate"):  # the rule behind the question, with where it is written
        card["rule"] = {"text": inp["gate"].get("rule_text"), "why": inp["gate"].get("why")}
    approved_at = {"dist": rc["dist"]} if rc.get("dist") else {}
    card["approved"] = {**approved_at, "unit_price": rc["unit_price"], "qty": qty, "ppv": rc["ppv"]}
    card["now"] = off
    if placed:
        card["placed"] = [
            {**{k: p[k] for k in ("dist", "qty", "unit_price")}, "confirmed": p["how"] != "unknown_expired"}
            for p in placed
        ]
    with trace.span(run_id, inst, "relate", "ask_create", line=line, reason="CHANGED_LINE"):
        graph.ask_create(f"{inst}:decision", inst, "decision", inp["po"], [line], "line", card)
    return {"card": card, "boot": trace.BOOT}


# --- a confirmed price above the approval --------------------------------------------------------


MOST_NAMED = 4  # amounts shown on the card of an answer that leaves the price open


def ack_options(rc: Mapping, ack: float) -> list[Option]:
    qty, extra = rc["qty"], round((ack - rc["unit_price"]) * rc["qty"], 2)
    dispute = f"Ask the supplier to bill the approved USD {rc['unit_price']} (the order stands)."
    accept = f"Accept USD {ack} for these {qty} pieces: USD {extra} over approval."
    return [
        {"id": "dispute", "orders": [], "extra_usd": 0.0, "text": dispute},
        {"id": "accept", "orders": [], "extra_usd": extra, "text": accept},
    ]


def ack_card(ctx: object, inp: dict) -> dict:
    """The handoff from the acknowledgement reader to the card writer: a supplier confirmed a line
    above its approved price, and the manager gets one card for it (the order stands; dispute the
    price, or accept it). The ask has a fixed id, so a card written again after a kill is the same card."""
    run_id, inst = base.ctxinfo(inp)
    line, rc, ack = inp["line"], inp["receipt"], inp["ack"]
    base.kill_point(inp, f"handoff:{line}")
    at = {"dist": rc["dist"]} if rc.get("dist") else {}
    if "open" in inp:
        return _open_card(inp, at)
    qty, options = rc["qty"], ack_options(rc, ack)
    off = {**at, "unit_price": ack, "stock": qty, "confirmed_by": "supplier acknowledgement"}  # every piece confirmed
    why = "the supplier confirmed a price above the approval"
    about = {"line": line, "mpn": BY_LINE[line].mpn, "qty": qty, "why": why}
    card, _ = base.ask_model(
        inp,
        "ask_card",
        lambda: model.ask_card(about, rc, off, options),
        line=line,
        facts={"reason": "ACK_ABOVE_APPROVAL"},
    )
    card |= {
        "options_full": options,
        "approved": {**at, "unit_price": rc["unit_price"], "qty": qty, "ppv": rc["ppv"]},
        "now": off,
    }
    ev = f"ack_review_{line}"
    with trace.span(run_id, inst, "relate", "ask_create", ask=ev, line=line):
        graph.ask_create(f"{inst}:{ev}", inst, ev, inp["po"], [line], "ack", card, "manager")
    return {"line": line, "event": ev, "boot": trace.BOOT}


def _open_card(inp: dict, at: dict) -> dict:
    """The card for an acknowledgement that confirms no one price (open_answers.py). Code writes it, no model call;
    it offers no "accept", because there is no confirmed price to accept."""
    run_id, inst = base.ctxinfo(inp)
    line, rc, ev = inp["line"], inp["receipt"], inp["event"]
    named = ", ".join(f"{x:g}" for x in inp["open"][:MOST_NAMED])
    amounts = f" Amounts in its answer: {named}." if named else ""
    keep = f"Tell the supplier that the approved USD {rc['unit_price']} stands (the order stays as it is)."
    ask = "Ask the supplier which price in USD it confirms, before its bill is paid."
    card = {
        "title": f"Line {line}: the supplier has not confirmed a price",
        "note": f"Why: {inp['why']}.{amounts} The order stands at the approved price; nothing was changed.",
        "options_full": [
            {"id": "dispute", "orders": [], "extra_usd": 0.0, "text": keep},
            {"id": "ask", "orders": [], "extra_usd": 0.0, "text": ask},
        ],
        "approved": {**at, "unit_price": rc["unit_price"], "qty": rc["qty"], "ppv": rc["ppv"]},
        "now": {**at, "unit_price": None, "stock": None},
    }
    with trace.span(run_id, inst, "relate", "ask_create", ask=ev, line=line):
        graph.ask_create(f"{inst}:{ev}", inst, ev, inp["po"], [line], "ack", card, "manager")
    return {"line": line, "event": ev, "boot": trace.BOOT}


# --- an order or expedite with no answer -----------------------------------------------------------

# Title and the two answers, for an order and for an expedite.
UNKNOWN = {
    "order": (
        "Did the supplier get the order for line {line}?",
        {
            "found": "The supplier has it: send nothing",
            "resend": "The supplier does not have it: look once more, then send",
        },
    ),
    "expedite": (
        "Was the expedite for line {line} charged?",
        {
            "found": "The supplier charged it: pay nothing more",
            "resend": "The supplier did not: look once more, then ask again",
        },
    ),
}


def unknown_card(ctx: object, inp: dict) -> dict:
    """An order or an expedite got no answer and the lookups found nothing: it may still land, and the
    supplier has no idempotency key. One card to the manager for that line: ask the supplier, then say
    whether it has it. Code writes it (no model call); the ask has a fixed id, so a card written again
    after a kill is the same card."""
    run_id, inst = base.ctxinfo(inp)
    line, ev, what = inp["line"], inp["event"], inp.get("what", "order")
    note = "Sent, no answer, not found by the lookups. It may still land: ask the supplier."
    if "recorded_usd" in inp:
        usd = f", USD {inp['recorded_usd']:.2f}" if inp["recorded_usd"] is not None else ""
        note = f"Our record says it was paid{usd}, but the supplier's page does not show it. Ask the supplier."
    title, answers = UNKNOWN["expedite" if what == "expedite" else "order"]
    card = {
        "title": title.format(line=line),
        "note": note,
        "order": {"qty": inp.get("qty"), "unit_price": inp.get("price"), "dist": inp.get("dist")},
        "options_full": [{"id": k, "text": text, "extra_usd": 0.0} for k, text in answers.items()],
    }
    with trace.span(run_id, inst, "relate", "ask_create", ask=ev, line=line):
        graph.ask_create(f"{inst}:{ev}", inst, ev, inp["po"], [line], "unknown", card)
    trace.emit(run_id, inst, "step", "unknown_card", line=line, event=ev, what=what, part=BY_LINE[line].name)
    return {"line": line, "event": ev, "boot": trace.BOOT}


def ask_housekeeping(ctx: object, inp: dict) -> dict:
    run_id, inst = base.ctxinfo(inp)
    to = {"to": inp["to"]} if inp.get("to") else {}
    trace.emit(run_id, inst, "step", inp["what"], line=inp.get("line"), event=inp.get("event"), **to)
    if inp["what"] == "expire":
        graph.ask_status(inp["ask_id"], "expired")
    if inp["what"] == "escalate":  # rule 8: the question now waits for the approver's deputy
        graph.ask_escalate(inp["ask_id"], inp["to"], inp["from"])
    return {"boot": trace.BOOT}


# --- a part that arrives after production starts -------------------------------------------------


def replan_options(x: Mapping, start: int, unit_price: float) -> list[Option]:
    """The two answers code offers for a late part: pay the supplier's fee to expedite the pieces
    still to come, or start production in the week they arrive."""
    fee = round(unit_price * rules.RULESET["limits"]["build"]["expedite_fee"], 4)
    extra = round(fee * x["still_to_come"], 2)
    later = int(math.ceil(x["eta_week"]))
    needed = x["need"] - x.get("received", 0) if x.get("need") else x["still_to_come"]
    spare = f" ({needed} are needed)" if needed < x["still_to_come"] else ""
    return [
        {
            "id": "expedite",
            "orders": [],
            "extra_usd": extra,
            "on_time": True,
            "fee_per_unit": fee,
            "text": f"Pay USD {fee} a piece to expedite the {x['still_to_come']} pcs still to come{spare}: "
            f"USD {extra} in all, here a week after paying.",
        },
        {
            "id": "start_later",
            "orders": [],
            "extra_usd": 0,
            "on_time": False,
            "start_week": later,
            "text": f"Start production in week {later} instead of week {start}; nothing extra to pay.",
        },
    ]


def replan_card(ctx: object, inp: dict) -> dict:
    """A part arrives after production starts: the card writer words one card with two options
    code wrote, pay to expedite or start later (rule 9)."""
    run_id, inst = base.ctxinfo(inp)
    x, start = inp["status"], inp["start_week"]
    line, b = x["line"], BY_LINE[x["line"]]
    options = replan_options(x, start, min(o["unit_price"] for o in x["orders"]))
    delivery = {
        **{k: x[k] for k in ("ordered", "still_to_come", "eta_week")},
        "start_week": start,
        "supplier_slipped": x["slipped"],
    }
    about = {"line": line, "part": b.name or b.description}
    card, _ = base.ask_model(
        inp,
        "ask_card",
        lambda: model.replan_card(about, delivery, options),
        line=line,
        facts={"reason": "LATE_PART"},
    )
    card["options_full"] = options
    card["delivery"] = delivery
    with trace.span(run_id, inst, "relate", "ask_create", line=line, reason="LATE_PART"):
        graph.ask_create(f"{inst}:replan", inst, "replan", inp["po"], [line], "replan", card)
    return {"card": card, "boot": trace.BOOT}
