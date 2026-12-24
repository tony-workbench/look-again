"""The questions a run is waiting on, the answers to them, and Stop. The phone inbox and the console's
approvals tab use the same routes.

The manager's key answers what waits for the purchasing manager or the deputy, the director's key what
waits for the operations director or the plant controller. On the console's own computer no key is
needed, and the record says the answer came from there.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time

from fastapi import APIRouter, Request

from . import config, graph, rules, safety, target, trace, web_state
from .bom import BY_LINE
from .log import log, utc_now
from .records import SUPPLIER_NAMES
from .schemas import (
    AnswerIn,
    ApiError,
    CardOption,
    InboxAsk,
    InboxOut,
    MovedLine,
    Ok,
    OrderAt,
    PackageLine,
    PackageLines,
    ResumeOut,
    StopIn,
    StopState,
)

router = APIRouter()
_answer_lock = threading.Lock()  # one answer per question, even when the console and the phone press together
_state_lock = threading.Lock()
_answered: set[str] = set()  # questions this console closed: a second press gets a clear answer
_not_kept: dict[str, tuple[dict, str]] = {}  # answers the run has but Relate could not keep yet
_seen_state: dict = {"text": "", "revision": int(time.time())}  # grows across restarts too
SUPPLIER = {dist: name.removeprefix("the ") for dist, name in SUPPLIER_NAMES.items()}  # as the options call them
SIGNATURES = ("po_approval", "director_approval", "director_line", "po_reapproval", "director_reapproval")
NO_DEPUTY = ("po_reapproval", "ack_review_")  # these run out without going to a deputy first


def level_of(a: dict) -> str:
    """manager or director: whose question it is. An escalated one names the deputy."""
    level = a.get("level") or "manager"
    return level if level in rules.LEVEL_ROLE else rules.AUTHORITY["approvers"].get(level, "manager")


def revision(a: dict) -> str:
    """Changes when the card or the people it waits for change."""
    text = json.dumps([a["event"], a.get("level"), a.get("card")], sort_keys=True, default=str)
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def _escalated(a: dict) -> bool:
    return a.get("level") not in (None, "manager", "director")


def answer_by(a: dict) -> str | None:
    """When the question goes to the deputy or, after that, runs out."""
    if not a.get("created"):
        return None
    last = _escalated(a) or a["event"].startswith(NO_DEPUTY)
    return utc_now(a["created"] + config.human(config.EXPIRE_AFTER_S if last else config.ESCALATE_AFTER_S))


def _shown_at(a: dict) -> str | None:
    """When an inbox first got this question. Kept in Relate, so it outlives this console."""
    seen = a.get("shown") or graph.ask_shown(a["id"])
    return utc_now(seen) if seen else None


@router.get("/api/asks")
def asks(po: str | None = None) -> list[dict]:
    with web_state.relate():
        return [{**a, "revision": revision(a), "answer_by": answer_by(a)} for a in graph.asks_open(po)]


def checked_answer(a: dict, body: AnswerIn) -> dict:
    """The answer as the workflow gets it: one of the options code wrote on the card, or a yes or no.
    Orders come only from what code wrote, never from the request."""
    if a["event"] not in SIGNATURES:
        ids = [o["id"] for o in (a.get("card") or {}).get("options_full", [])]
        if body.option not in ids or body.approve is not None:
            raise ApiError(400, "NOT_ON_THE_CARD", f"answer with one of the card's options: {', '.join(ids)}")
        return {"option": body.option}
    if body.approve is None or body.option is not None:
        raise ApiError(400, "YES_OR_NO", "answer this question with approve: true or false")
    return {"approve": body.approve} | ({"decisions": {}} if a["event"] == "po_reapproval" else {})


@router.post("/api/asks/{ask_id}/answer")
def answer(ask_id: str, body: AnswerIn, request: Request) -> Ok:
    """A person answers in the console or on the phone inbox (a live run started with phone=true)."""
    with _answer_lock:
        with web_state.relate():
            a = graph.ask_open(ask_id)
        if ask_id in _answered:  # also when Relate still shows it as open: the run has its answer
            _keep(ask_id)
            raise ApiError(409, "ASK_CLOSED", "this question was already answered")
        if a is None:
            raise ApiError(404, "NO_OPEN_QUESTION", "no open ask with that id")
        key_role, by = request.state.role, rules.role(a.get("level"))
        if key_role and key_role != level_of(a):
            raise ApiError(403, "WRONG_ROLE", f"this question waits for the {by}; open it with that person's link")
        rev = revision(a)
        if body.revision not in (None, rev):
            raise ApiError(409, "QUESTION_CHANGED", "this question changed since you opened it; read it again")
        data = checked_answer(a, body)
        # who answers is the role the question waits for (rule 8), never what the page says
        rid, via = request.state.request_id, f"the {key_role}'s link" if key_role else "the console's own computer"
        data |= {"by": by, "request": rid}
        with web_state.engine():
            client = target.client()
            try:
                client.raise_workflow_event(a["instance"], a["event"], data=data)
            finally:
                client.close()
        _answered.add(ask_id)
        shown = body.shown_at or (utc_now(a["shown"]) if a.get("shown") else None)
        _record(a, data, via, shown)
        _not_kept[ask_id] = ({**data, "revision": rev, "shown_at": shown}, f"{by}, from {via}")
        _keep(ask_id)
    return Ok()


def _keep(ask_id: str) -> None:
    """Write the answer to Relate; one that could not be written is tried again at the next press."""
    if kept := _not_kept.get(ask_id):
        with web_state.relate():
            graph.ask_answer(ask_id, *kept)
        del _not_kept[ask_id]


def _record(a: dict, data: dict, via: str, shown: str | None) -> None:
    """The answer in the run's own trace, under the request's id, so a press can be followed to its order."""
    run = safety.run_of(a["instance"])
    lines = a.get("lines") or []
    facts = {"ask": a["event"], "by": data["by"], "via": via, "request": data["request"], "shown_at": shown}
    if run and (config.RUNS / run).is_dir():
        trace.emit(run, a["instance"], "console", "answer", line=lines[0] if len(lines) == 1 else None, **facts)
    log("question_answered", run=run, instance=a["instance"], **facts)


def _options(card: dict) -> list[CardOption]:
    return [CardOption(id=o["id"], text=o["text"], extra_usd=o.get("extra_usd")) for o in card.get("options_full", [])]


def _supplier(offer: dict) -> str:
    return SUPPLIER.get(offer.get("dist") or "dk", str(offer.get("dist")))


def _named(record: dict | None) -> dict | None:
    """The record with its supplier's plain name, when it says which supplier it is."""
    return {**record, "supplier": _supplier(record)} if record and record.get("dist") else record


def _order_at(order: dict, qty: int = 0) -> OrderAt:
    return OrderAt(supplier=_supplier(order), qty=order.get("qty", qty), unit_price=float(order["unit_price"]))


def _count(rows: list | None) -> int | None:
    return None if rows is None else len(rows)


def _moved(card: dict) -> list[MovedLine] | None:
    """The lines that changed since the whole order was approved. None for a signature that is not asked again."""
    rows = card.get("moved")
    if rows is None and card.get("changed"):  # a run started on the code from before the card had them
        before = [(n, card["approved"][str(n)], card["now"][str(n)]) for n in card["changed"] if card.get("now")]
        rows = [
            {"line": n, "approved": was, "now": [{**now, "qty": now.get("order_qty", was["qty"])}]}
            for n, was, now in before
        ]
    if rows is None:
        return None
    return [
        MovedLine(
            line=x["line"],
            part=BY_LINE[x["line"]].name if x["line"] in BY_LINE else None,
            approved=_order_at(x["approved"]),
            now=[_order_at(o) for o in x["now"]],
            why=x.get("why") or [],
        )
        for x in rows
    ]


WHOLE_ORDER = ("po_approval", "director_approval")
AGAIN = ("po_reapproval", "director_reapproval")  # the changed lines are on the card, the others in the list


def _unchanged(x: dict) -> PackageLine:
    part = BY_LINE[x["line"]].name if x["line"] in BY_LINE else None
    return PackageLine(
        line=x["line"],
        part=part,
        supplier=_supplier(x),
        qty=x["qty"],
        need=x["need"],
        unit_price=float(x["unit_price"]),
    )


@router.get("/api/asks/{ask_id}/lines")
def lines(ask_id: str) -> PackageLines:
    """Every line of the order that an open signature is about, from the package saved in Relate. When the whole
    order is approved again: the lines that did not change, as they were approved."""
    with web_state.relate():
        a = graph.ask_open(ask_id)
        if a is None or a["event"] not in WHOLE_ORDER + AGAIN:
            raise ApiError(404, "NO_OPEN_QUESTION", "no open signature with that id")
        card = a.get("card") or {}
        if (same := card.get("same")) is not None:
            return PackageLines(lines=[_unchanged(x) for x in same])
        po = f"24117-{safety.run_of(a['instance'])}"
        found = graph.package_lines(po, card.get("package"))
    if found is None:
        raise ApiError(404, "NO_PACKAGE", "this order has no saved list of lines")
    return PackageLines(
        lines=[
            PackageLine(
                line=x["line"],
                part=x.get("part"),
                supplier=_supplier(x["chosen"]),
                qty=x["qty"],
                need=x.get("need", x["qty"]),
                unit_price=float(x["chosen"]["unit_price"]),
            )
            for x in found
        ]
    )


def _state_revision(state: dict) -> int:
    """One more than before whenever the questions, the run or Stop changed."""
    text = json.dumps(state, sort_keys=True, default=str)
    with _state_lock:
        if text != _seen_state["text"]:
            _seen_state.update(text=text, revision=_seen_state["revision"] + 1)
        return _seen_state["revision"]


def _kind_fields(a: dict, card: dict) -> dict | None:
    """What only this kind of question shows; None for one the phone inbox does not draw."""
    event = a["event"]
    if event == "decision" or event.startswith("ack_review_"):
        now = card.get("now") or {}
        approved = card.get("approved")
        return {
            "kind": "line",
            "approved": approved
            and {"supplier": _supplier(approved)} | {k: approved.get(k) for k in ("unit_price", "qty")},
            "now": {"supplier": _supplier(now)} | {k: now.get(k) for k in ("unit_price", "stock", "lead_weeks")},
            "placed": [
                {"supplier": _supplier(p), "qty": p["qty"], "confirmed": p["confirmed"]}
                for p in card.get("placed") or []
            ]
            or None,
            "rule": (card.get("rule") or {}).get("text"),  # the rule Rulegate asked under, with where it is written
        }
    if event.startswith("unknown_"):  # sent, no answer, not found: did the supplier get it?
        return {"kind": "unknown", "order": _named(card.get("order"))}
    if event == "replan":  # a part that arrives after production starts (rule 9)
        return {"kind": "late", "delivery": _named(card.get("delivery"))}
    if event in SIGNATURES:  # rule 8
        return {"kind": "sign", "moved": _moved(card), "unchanged": _count(card.get("same"))} | {
            k: card.get(k)
            for k in ("total", "package", "package_summary", "minimum_orders", "line", "choice", "extra_usd")
        }
    return None


def inbox_ask(a: dict, key_role: str | None) -> InboxAsk | None:
    card = a.get("card") or {}
    own = _kind_fields(a, card)
    if own is None:
        return None
    if own["kind"] != "sign":
        line = (a.get("lines") or [None])[0]
        part = BY_LINE.get(line) if line else None
        own |= {"line": line, "part": part.name if part else None, "options": _options(card)}
        own |= {"title": card.get("title"), "note": card.get("note")}
    rev = revision(a)
    return InboxAsk.model_validate(
        {
            **own,
            "id": a["id"],
            "event": a["event"],
            "revision": rev,
            "asked_at": utc_now(a["created"]) if a.get("created") else None,
            "answer_by": answer_by(a),
            "shown_at": _shown_at(a),
            "can_answer": key_role in (None, level_of(a)),
            "for": rules.role(a.get("level")),
            "escalated": _escalated(a),
        }
    )


@router.get("/api/inbox")
def inbox(request: Request) -> InboxOut:
    run, key_role = web_state.current_run(), request.state.role
    with web_state.relate():
        questions = graph.asks_open(f"24117-{run}") if run else []
        out = [q for q in (inbox_ask(a, key_role) for a in questions) if q]
    stopped = safety.state()
    rev = _state_revision({"run": run, "asks": [[q["id"], revision(q)] for q in questions], "stopped": stopped})
    return InboxOut(run=run, revision=rev, role=key_role, asks=out, stopped=StopState(**stopped) if stopped else None)


@router.get("/api/safety")
def safety_state() -> dict:
    """The kill switch (on or off, who and why) and the stop reports, newest last."""
    s = safety.state()
    return {
        "stopped": bool(s),
        **(s or {}),
        "stop_sync": safety.unsynced(),
        "reports": safety.reports()[-5:],
        "limits": {
            "orders_per_minute": safety.MAX_ORDERS_PER_MINUTE,
            "supplier_errors": safety.MAX_SUPPLIER_ERRORS,
            "tokens_per_run": safety.MAX_TOKENS_PER_RUN,
        },
    }


@router.post("/api/stop")
def stop_all(request: Request, body: StopIn | None = None) -> StopState:
    """Hold every order and model call now; nothing is lost, Resume carries on."""
    b, run = body or StopIn(), web_state.current_run()
    log("stop_pressed", "warning", run=run, request=request.state.request_id, source=b.source)
    return StopState(**safety.stop(b.source, b.reason, run))


@router.post("/api/resume")
def resume_all(request: Request, body: StopIn | None = None) -> ResumeOut:
    source = body.source if body else "Resume button"
    log("resume_pressed", run=web_state.current_run(), request=request.state.request_id, source=source)
    return ResumeOut(resumed=safety.resume())
