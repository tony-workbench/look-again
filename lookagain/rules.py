"""Every order is checked by Rulegate before it goes out.

The rules are written in policy/purchasing.md and kept as data in policy/purchasing.json. Rulegate
keeps them, and the run's history, in a Relate store of its own (runs/<run>/rules): the manager's
approvals, what changed at the supplier after an approval, every lookup and every order. Before an
order, Rulegate walks that graph and answers:

  allow      send it
  do_first   approve:      the approval no longer covers the line (something changed after it, or it
                           ran out): ask the manager, about this line only
             order.lookup: the order was sent before and its answer never came back: look it up first
  block      it is outside the approval, or the supplier already confirmed it: never sent, and the
             outside_approval breaker trips

Code only turns numbers into facts (which kind of change, which kind of order: facts() and
order_kind()); which rule reaches an action, whether an approval still covers it and whether a
lookup was done are walks over the graph. Every fact and decision is also written to the trace,
so `python -m lookagain.replay` makes each decision again with Rulegate from the trace alone.

Targets are paths: '' is the PO, '131' a line, '131/dk' that line at one supplier. An approval
covers everything under its path (the PO's covers every line, the manager's answer for line 131 both
suppliers of the split); a change, an expiry, a lookup and an order are recorded at line/supplier,
so a change at 131/dk makes the PO's approval stale for 131/dk only.
"""

from __future__ import annotations

import itertools
import json
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Concatenate, ParamSpec, TypeVar

from relate import Connection
from rulegate import gate, store
from rulegate.classify import Action

from . import config, lifecycle, trace
from .records import ChangeKind, Decision, InstanceId, Limit, LineNo, Offer, OrderKind, OrderRecord, Receipt, RunId
from .text_numbers import known_packaging

P = ParamSpec("P")
T = TypeVar("T")

ROOT = Path(__file__).resolve().parents[1]
RULESET = json.loads((ROOT / "policy" / "purchasing.json").read_text())
APPROVAL_TTL_S = RULESET["limits"]["approval_hours"] * 3600  # how long an approval covers a line (purchasing.md line 6)


PRICE_EPS = 1e-12  # two prices closer than this are the same price


def max_price(rc: Receipt) -> float:
    """The highest unit price an approval allows: the approved price plus its variance (purchasing.md lines 6 and 10)."""
    return rc["unit_price"] * (1 + rc["ppv"])


def above_variance(price: float, rc: Receipt, eps: float = PRICE_EPS) -> bool:
    return price > max_price(rc) + eps


SESSION = "po"
NO_INSTANCE = InstanceId("-")  # a decision asked for outside a workflow

_lock = threading.Lock()
_open: dict[str, OnItsThread] = {}
_calls = itertools.count()


def connect(where: str, ruleset: dict | None = None) -> Connection:
    """A Rulegate store with the purchasing rules loaded ('…/rules' on disk, or ':memory:').
    `ruleset`: other rules as data (lookagain/whatif.py drops one to see what it decided)."""
    db = store.connect(where)
    store.load(db, ruleset or RULESET, replace=True)
    return db


class OnItsThread:
    """A store on disk, used only from the one thread that opened it (a Relate connection is
    thread-affine; the worker's activities run on many threads)."""

    def __init__(self, where: str) -> None:
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="rulegate")
        self.db = self.pool.submit(connect, where).result()

    def run(self, fn: Callable[Concatenate[Connection, P], T], *args: P.args, **kw: P.kwargs) -> T:
        return self.pool.submit(fn, self.db, *args, **kw).result()


Store = OnItsThread | Connection


def db_for(run_id: RunId) -> OnItsThread:
    """The run's store, opened once per worker. A new worker after a crash opens the same one."""
    with _lock:
        if run_id not in _open:
            _open[run_id] = OnItsThread(str(config.RUNS / run_id / "rules"))
        return _open[run_id]


def close_all() -> None:
    """Close every store this process opened, each on its own thread. The files stay."""
    with _lock:
        for held in _open.values():
            held.run(lambda db: db.close())
            held.pool.shutdown()
        _open.clear()


def _on(db: Store, fn: Callable[[Connection], T]) -> T:
    return db.run(fn) if isinstance(db, OnItsThread) else fn(db)


def target(line: LineNo | None = None, dist: str | None = None) -> str:
    return "" if line is None else f"{line}" if dist is None else f"{line}/{dist}"


def facts(rc: Receipt, off: Offer, qty: int) -> list[tuple[ChangeKind, str]]:
    """What moved at the supplier since the approval, as kinds of change (policy/purchasing.md line 6),
    each with what was read. This is the only place that says what counts as a change: decide.classify asks here."""
    out: list[tuple[ChangeKind, str]] = []
    life = lifecycle.of(off)
    if life and life.kind in ("ended", "unknown"):
        kind: ChangeKind = "offer.eol" if life.kind == "ended" else "offer.status"
        out.append((kind, f"the supplier's status for the part: {life.shown}"))
    if off["stock"] < qty:
        what = "the line needs" if (rc.get("need") or qty) == qty else "the order is for"
        out.append(("offer.short", f"stock {off['stock']:,}, {what} {qty:,}"))
    if off["packaging"] != rc.get("packaging", off["packaging"]) or off["moq"] != rc.get("moq", off["moq"]):
        out.append(("offer.terms", f"packaging {known_packaging(off['packaging'])}, minimum order {off['moq']}"))
    if above_variance(off["unit_price"], rc):
        out.append(
            ("offer.price_up", f"USD {off['unit_price']} a piece, approved USD {rc['unit_price']} plus {rc['ppv']:.0%}")
        )
    return out


def approved_limits(rc: Receipt) -> list[Limit]:
    """What the approval allows per supplier: as kept with it, or worked out for the workflow's own copy."""
    if "limits" not in rc:
        return limits_for(rc)
    limits = rc["limits"]
    return (json.loads(limits) if isinstance(limits, str) else limits) or []


def order_kind(
    rc: Receipt | None, dist: str, qty: int, price: float, record: OrderRecord | None
) -> tuple[OrderKind, str]:
    """The kind of an order about to be sent, and in words why: from the approval's limits and the
    line's order record at this supplier. With no approval at all it is a plain order, which
    Rulegate answers with 'approve first'."""
    if record and record.get("status") not in (None, "sent", "processing"):
        return "order.again", f"the supplier already confirmed order {record.get('order_id')}"
    missing = rc.get("authority") if rc is not None else None
    if missing not in (None, "ok"):  # rule 8: nobody with the authority approved it
        return "order.unauthorized", missing
    if rc is not None:
        lim = limit_of(rc, dist)
        if lim is None:
            return "order.outside", f"supplier {dist} is not approved"
        if qty > lim["qty"]:
            return "order.outside", f"{qty} pieces, {lim['qty']} approved"
        if price > lim["max_price"] + 1e-9:
            return "order.outside", f"USD {price} a piece, at most USD {lim['max_price']} approved"
    if record:  # sent before, answer never recorded
        return "order.resend", "sent before; its answer was never recorded"
    if rc is not None and price > rc["unit_price"] + PRICE_EPS:
        return "order.place.price_rise", f"USD {price} a piece, approved USD {rc['unit_price']} plus its variance"
    return "order.place", ""


AUTHORITY = RULESET["limits"]["authority"]
LEVEL_ROLE = {"manager": "purchasing manager", "director": "operations director"}


def role(level: str | None) -> str:
    """Who answers a question addressed to this level (an escalated one names the deputy)."""
    return LEVEL_ROLE.get(level or "manager", level or "purchasing manager")


def authority(approvers: list[str], extra_usd: float = 0.0, po_total: float | None = None) -> str:
    """Whether the people who approved cover what was approved (purchasing.md rule 8): 'ok', or
    in words what is missing."""
    levels = {AUTHORITY["approvers"].get(a) for a in approvers or []}
    if not levels & {"manager", "director"}:
        return "approved by nobody with purchasing authority"
    if (extra_usd or 0) > AUTHORITY["line_director_above_usd"] + 1e-9 and "director" not in levels:
        return f"USD {extra_usd:,.2f} above the approval needs the operations director too"
    if po_total is not None and po_total > AUTHORITY["po_director_above_usd"] and "director" not in levels:
        return f"a PO of USD {po_total:,.2f} needs the operations director too"
    return "ok"


OfferT = TypeVar("OfferT", Offer, dict)


def order_qty(offer: Mapping, need: int) -> int:
    """The pieces an order at this offer has: what the line needs, or the supplier's minimum when that is more."""
    return max(need, offer.get("moq") or 1)


def full_cost(offer: Mapping, need: int) -> float:
    """What covering the line at this offer costs in all: a minimum order above the need is paid in full (rule 7)."""
    return round(offer["unit_price"] * order_qty(offer, need), 6)


def pick_offer(offers: list[OfferT], qty: int, weeks: int) -> OfferT:
    """Rule 7: of the offers that cover the line within the window, the one that costs least in all; if
    none does, the one that covers it soonest. Stock ships now; the rest comes after lead_weeks
    (0 means no date given, so it does not cover)."""

    def covers(o: OfferT) -> bool:
        return o["stock"] >= order_qty(o, qty) or 0 < o["lead_weeks"] <= weeks

    ok = [o for o in offers if covers(o)]
    if ok:
        return min(ok, key=lambda o: (full_cost(o, qty), o["dist"] != "dk"))
    return min(offers, key=lambda o: (o["lead_weeks"] if o["lead_weeks"] > 0 else 10**6, full_cost(o, qty)))


def limits_for(receipt: Receipt) -> list[Limit]:
    """What one approval allows, per supplier: kept with the approval, read by order_kind()."""
    chosen = receipt.get("decision_orders")
    if chosen is not None:  # the manager's choice; skip = nothing allowed
        return [{"dist": o["dist"], "qty": o["qty"], "max_price": o["unit_price"]} for o in chosen]
    dist = receipt.get("dist") or "dk"  # approvals from before the supplier was named are the primary's
    return [{"dist": dist, "qty": receipt["qty"], "max_price": round(max_price(receipt), 6)}]


def limit_of(rc: Receipt | None, dist: str) -> Limit | None:
    """What the approval allows at one supplier (qty, max_price), or None."""
    if rc is None:
        return None
    return next((x for x in approved_limits(rc) if x["dist"] == dist), None)


def expired(rc: Receipt | None, now: float | None = None) -> bool:
    until = rc.get("expires") if rc else None
    return until is not None and (now or time.time()) > until


def note(
    db: Store,
    kind: str,
    where: str,
    text: str,
    run_id: RunId | None = None,
    inst: InstanceId = NO_INSTANCE,
    line: LineNo | None = None,
) -> None:
    """Something that happened: an approval, a change at the supplier, a lookup, an order sent."""
    call = f"{kind}:{where}:{next(_calls)}:{time.time_ns()}"

    def go(d: Connection) -> None:
        act = Action(kind=kind, target=where, text=text)
        gate.record(d, act, gate.Verdict("allow", act, gate.scope_of(d, where)), SESSION, call)
        gate.finished(d, SESSION, call, ok=True)
        if run_id:  # on the store's one thread, so the trace has Rulegate's order of events
            trace.emit(run_id, inst, "rules", "note", line=line, act_kind=kind, target=where, text=text)

    with _lock:
        _on(db, go)


def check(
    db: Store,
    kind: str,
    where: str,
    text: str = "",
    run_id: RunId | None = None,
    inst: InstanceId = NO_INSTANCE,
    line: LineNo | None = None,
) -> Decision:
    """Rulegate's decision on one order, with the rules behind it. Reads only."""

    def go(d: Connection) -> Decision:
        v = gate.check(d, Action(kind=kind, target=where, text=text), SESSION)
        if v.decision == "do_first" and "approve" in [k for k, _ in v.do_first]:
            # say what made the approval stale, in the words recorded with each change
            row = gate.prerequisite(d, SESSION, "approve", where)
            said = "; ".join(t for t in (row or {}).get("changed_by") or [] if t)
            v.do_first = [(k, said or r if k == "approve" else r) for k, r in v.do_first]
        return _out(v, kind, where, run_id, inst, line, text)

    with _lock:
        return _on(db, go)


def _out(
    v: gate.Verdict, kind: str, where: str, run_id: RunId | None, inst: InstanceId, line: LineNo | None, text: str
) -> Decision:
    out: Decision = {
        "decision": v.decision,
        "kind": kind,
        "target": where,
        "rules": [r["id"] for r in v.decisive],
        "first": [k for k, _ in v.do_first],
        "why": [why for _, why in v.do_first] + list(v.notes),
        "rule_text": [f"{r['text']} [{', '.join(r['source'])}]" for r in v.decisive],
        "guides": [r["id"] for r in v.guides],
    }
    if run_id:
        trace.emit(
            run_id,
            inst,
            "rules",
            "check",
            line=line,
            act_kind=kind,
            target=where,
            text=text,
            decision=out["decision"],
            rules=out["rules"],
            first=out["first"],
            guides=out["guides"],
        )
    return out


def before_ordering(
    db: Store,
    rc: Receipt,
    offer: Offer,
    run_id: RunId | None = None,
    inst: InstanceId = NO_INSTANCE,
    line: LineNo | None = None,
) -> Decision:
    """The line was just read: what moved since the approval goes into the history, then Rulegate
    says whether the approval still covers ordering the line now."""
    where = target(line, offer["dist"])
    moved = facts(rc, offer, rc["qty"])
    for kind, words in moved:
        note(db, kind, where, words, run_id, inst, line)
    # After a change the old approval's limits no longer apply (the manager sets new ones), so a
    # price past them is the change itself, not an order outside the approval.
    kind, why = ("order.place", "") if moved else order_kind(rc, offer["dist"], rc["qty"], offer["unit_price"], None)
    return check(db, kind, where, why, run_id, inst, line)


def cite(rule_id: str) -> dict:
    """Where a rule is written: its id, text, file and line (for the graph and the manager's card)."""
    r = next(x for x in RULESET["rules"] if x["id"] == rule_id)
    src = next(x for x in RULESET["sources"] if x["id"] == r["source"])
    return {"id": rule_id, "text": r["text"], "file": src["file"], "line": r["line"]}
