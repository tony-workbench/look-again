"""The purchase run: read and match the offers, get the PO approved, order line by line, then collect
the answers, the acknowledgements and the deliveries. The four modes are described in workflow.py."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import cast

import dapr.ext.workflow as wf
from dapr.ext.workflow._durabletask.task import Task

from . import activities as A
from . import config, lifecycle, rules
from .activities_approve import MATCH_BATCH
from .decide import classify
from .records import Offer, Receipt
from .text_numbers import known_packaging
from .workflow_base import DIRECTOR, MANAGER, Flow, Steps, set_status, workflow
from .workflow_build import clear_to_build
from .workflow_lines import ask_line, confirm_order

OFFER_KEYS = ("dist", "unit_price", "stock", "lead_weeks", "packaging", "moq")


def _not_approved(
    ctx: wf.DaprWorkflowContext,
    base: dict,
    mode: str,
    lines: list,
    total: float,
    event: str,
    declined: bool = False,
) -> Steps[dict]:
    """The approval ran out with no answer, or the approver refused to sign: nothing is ordered, the run ends."""
    more = {"declined": True} if declined else {}
    yield ctx.call_activity(A.finish, input={**base, "summary": {"expired": event, **more}})
    set_status(ctx, phase="expired", ordered=0, total=len(lines), expired=event, **more)
    return {
        "instance": ctx.instance_id,
        "mode": mode,
        "lines": len(lines),
        "total_approved": total,
        "resumed_at": None,
        "asked_lines": [],
        "held_lines": [],
        "reconcile": None,
        "results": {},
        "expired": event,
        **more,
    }


@workflow("purchase_run")
def purchase_run(ctx: wf.DaprWorkflowContext, inp: dict) -> Steps[dict]:
    po = Purchase(Flow(ctx, inp))
    yield from po.read_offers()
    yield from po.match()
    ended = yield from po.approve()
    ended = ended or (yield from po.order_lines())
    return ended or (yield from po.wrap_up())


def signed_by(ans: dict | None) -> bool:
    """An answer that approves: not one that ran out, and not Do not sign."""
    return ans is not None and ans.get("approve") is not False


def raised_lines(rows: Mapping[int, Mapping]) -> list[dict]:
    """The lines ordered in more pieces than they need, because of a supplier's minimum order; for the signature."""
    out = []
    for n, x in rows.items():
        need = x.get("need") or x["qty"]
        if x["qty"] > need:
            extra = round((x["qty"] - need) * x["unit_price"], 2)
            out.append({"line": n, "need": need, "qty": x["qty"], "extra_usd": extra})
    return out


def _order_at(x: Mapping) -> dict:
    return {"dist": x.get("dist") or "dk", "qty": x["qty"], "unit_price": x["unit_price"]}


def compared(approved: Mapping[int, Receipt], asked: Mapping[int, Receipt], fresh: Mapping[int, dict]) -> dict:
    """What a signature on the whole order again is about. `moved`: each line whose supplier, pieces, price or
    offer changed, as it was approved and as it would be ordered now; `same`: the others. `fresh` has the offers
    of the lines still to order."""
    moved, same = [], []
    for n, rc in approved.items():
        orders = asked[n].get("decision_orders")
        was, now = _order_at(rc), [_order_at(o) for o in ([asked[n]] if orders is None else orders)]
        found = rules.facts(rc, cast(Offer, fresh[n]), rc["qty"]) if n in fresh else []
        if found or now != [was]:
            why = [text for kind, text in found if kind not in ("offer.price_up", "offer.terms")]
            if "offer.terms" in dict(found):  # the supplier writes the packaging: only a word we know is shown
                o = fresh[n]
                why.append(f"{known_packaging(o['packaging'])}, minimum order {o['moq']:,}")
            life = lifecycle.of(fresh.get(n))
            if life and life.kind == "nrnd":
                why.append(f"the supplier's status for the part: {life.shown}")
            moved.append({"line": n, "approved": was, "now": now, "why": why})
        else:
            same.append({"line": n, **was, "need": rc.get("need") or rc["qty"]})
    return {"moved": moved, "same": same}


def line_class(cls: str, gate: dict | None) -> str:
    """How a line just read is handled. Look Again: Rulegate's answer (`gate`); the other ways use the
    rule in decide.py (`cls`)."""
    if not gate:
        return cls
    if gate["decision"] == "block":
        return "refused"
    if gate["decision"] == "do_first":
        return "changed"
    if gate["guides"]:
        return "within_ppv"
    return "unchanged" if cls == "changed" else cls


class Purchase:
    """One PO on its way through the run. Each method is one part of it, in the order they are called."""

    def __init__(self, flow: Flow) -> None:
        self.flow, self.mode = flow, flow.inp["mode"]
        self.check = self.mode in ("look_again", "reapprove")
        self.lines: list[dict] = []
        self.offers: dict[int, dict] = {}
        self.alts: dict[int, dict] = {}
        self.reasons: dict = {}
        self.drafted: list[dict] = []
        self.receipts: dict[int, Receipt] = {}
        self.pieces: dict[int, int] = {}  # what to order of each line, once the package says it
        self.package: dict | None = None
        self.signed: list[str] = []  # who approved the PO, the manager first
        self.total = 0.0
        self.pending: list[Task] = []
        self.held: list[int] = []
        self.asked: list[int] = []
        self.results: dict[int, dict] = {}
        self.boot: str | None = None  # the worker that did the last step
        self.resumed_at: int | None = None
        self.reapproved = False

    # --- before the approval ---------------------------------------------------------------------

    def _read_all(self, lines: Iterable[dict], purpose: str, **more: object) -> Steps[list[dict]]:
        flow = self.flow
        return (
            yield wf.when_all(
                [
                    flow.ctx.call_activity(
                        A.read_offer,
                        input={
                            **flow.base,
                            "line": x["line"],
                            "purpose": purpose,
                            **(self._where(x["line"]) if self.receipts else {}),
                            **more,
                        },
                        retry_policy=flow.retry,
                    )
                    for x in lines
                ]
            )
        )

    def read_offers(self) -> Steps[None]:
        flow = self.flow
        r = yield flow.ctx.call_activity(A.expand_bom, input=flow.base, retry_policy=flow.retry)
        flow.note("expand_bom", r)
        self.lines, self.boot = r["lines"], r["boot"]
        flow.status(phase="read", ordered=0, total=len(self.lines))
        reads = yield from self._read_all(self.lines, "approval")
        for o in reads:
            flow.note("read_offer:approval", o, o["line"])
        self.offers = {o["line"]: o for o in reads}
        # The second approved supplier's offer too, for each line that has one (A: the offers compared).
        if flow.feats["approval-package"]:
            more = yield from self._read_all([x for x in self.lines if x.get("alt")], "compare", dist="alt")
            self.alts = {o["line"]: o for o in more}
        self.total = round(sum(x["qty"] * self.offers[x["line"]]["unit_price"] for x in self.lines), 2)

    def _described(self, x: dict) -> dict:
        """A line as the line matcher's question describes it: the part, the quantity and its offers."""
        n = x["line"]
        found = [self.offers[n], *([self.alts[n]] if n in self.alts else [])]
        return {
            "line": n,
            "mpn": x["mpn"],
            "part": x.get("name") or x.get("description"),
            "qty": x["qty"],
            "offers": [{k: o[k] for k in OFFER_KEYS} for o in found],
        }

    def match(self) -> Steps[None]:
        flow = self.flow
        self.drafted = [self._described(x) for x in self.lines]
        if not flow.crew:
            d = yield flow.act(A.draft_po, lines=self.drafted)
            flow.note("draft_po", d)
            self.reasons = d["reasons"]
            return
        batches = [self.drafted[i : i + MATCH_BATCH] for i in range(0, len(self.drafted), MATCH_BATCH)]
        parts = yield wf.when_all([flow.act(A.match_batch, batch=k, lines=b) for k, b in enumerate(batches)])
        for k, part in enumerate(parts):
            flow.note(f"match_batch:{k}", part)
        self.reasons = {n: why for part in parts for n, why in part["reasons"].items()}

    def _take_chosen(self, package: dict) -> list[dict]:
        """Order each line where the package says, in the pieces it says: they come from the kept result of
        that step, so a replay takes the same ones. Returns the lines raised to a supplier's minimum order."""
        for row in package["lines"]:
            n, dist = row["line"], row["chosen"]["dist"]
            self.offers[n] = next(o for o in (self.offers[n], self.alts.get(n)) if o and o["dist"] == dist)
            self.pieces[n] = row["qty"]
        self.total = round(sum(q * self.offers[n]["unit_price"] for n, q in self.pieces.items()), 2)
        return raised_lines(
            {r["line"]: {**r, "unit_price": self.offers[r["line"]]["unit_price"]} for r in package["lines"]}
        )

    # --- the approval ----------------------------------------------------------------------------

    def _ends(self, event: str, ans: dict | None) -> Steps[dict]:
        flow = self.flow
        return (
            yield from _not_approved(
                flow.ctx, flow.base, self.mode, self.lines, self.total, event, declined=ans is not None
            )
        )

    def approve(self) -> Steps[dict | None]:
        """The signatures the PO needs, then its receipts. Returns the run's result when it was not signed."""
        flow, old = self.flow, not self.flow.feats["escalation"]
        if flow.feats["approval-package"]:  # A: what the manager approves on, built once and kept in the history
            counted = {"full_cost": True} if flow.feats["full-cost"] else {}
            self.package = yield flow.act(A.approval_package, lines=self.drafted, reasons=self.reasons, **counted)
            flow.note("approval_package", self.package or {})
        raised = self._take_chosen(self.package) if self.package and flow.feats["full-cost"] else []
        # Level 1: the purchasing manager approves line by line (one receipt per line).
        flow.status(phase="approval", ordered=0, total=len(self.lines))
        pkg = self.package
        card = {"total": self.total, **({"package": pkg["hash"], "package_summary": pkg["summary"]} if pkg else {})}
        card |= {"minimum_orders": raised} if raised else {}
        lines = [x["line"] for x in self.lines]
        rq = yield flow.act(A.request_approval, event="po_approval", kind="po", lines=lines, card=card)
        flow.note("request_approval", rq)
        ans = yield from flow.wait("po_approval", escalate=None if old else MANAGER)
        if ans is None or not signed_by(ans):
            return (yield from self._ends("po_approval", ans))
        signed = [ans.get("by") or MANAGER]
        self.signed = signed
        self.receipts = {x["line"]: self._receipt(x) for x in self.lines}
        first = {"receipts": list(self.receipts.values()), "version": 1}
        if old:
            rr = yield flow.act(A.record_receipts, **first, approver=MANAGER)
            flow.note("record_receipts", rr)
        if self.total > config.DIRECTOR_LIMIT:  # level 2: the operations director signs off too
            card = {"total": self.total, **({"minimum_orders": raised} if raised else {})}
            rq = yield flow.act(
                A.request_approval, event="director_approval", kind="director", lines=[], level="director", card=card
            )
            flow.note("request_director", rq)
            ans = yield from flow.wait("director_approval", escalate=None if old else DIRECTOR)
            if ans is None or not signed_by(ans):
                return (yield from self._ends("director_approval", ans))
            signed.append(ans.get("by") or DIRECTOR)
        if not old:  # recorded once every signature it needs is in (rule 8)
            by = {"approver": " and ".join(signed), "approvers": signed, "po_total": self.total}
            rr = yield flow.act(A.record_receipts, **first, **by)
            flow.note("record_receipts", rr)
        return None

    def _receipt(self, x: dict) -> Receipt:
        o = self.offers[x["line"]]
        out: Receipt = {
            "line": x["line"],
            "unit_price": o["unit_price"],
            "qty": x["qty"],
            "ppv": x["ppv"],
            "fingerprint": o["fingerprint"],
            "packaging": o["packaging"],
            "moq": o["moq"],
        }
        if self.package:
            out["package"] = self.package["hash"]
        if self.pieces:
            out["dist"], out["qty"], out["need"] = o["dist"], self.pieces[x["line"]], x["qty"]
        return out

    # --- ordering, line by line --------------------------------------------------------------------

    def order_lines(self) -> Steps[dict | None]:
        """Returns the run's result when the whole-PO re-approval was not signed."""
        for i, x in enumerate(self.lines):
            n = x["line"]
            self.flow.status(
                phase="order",
                ordered=i,
                total=len(self.lines),
                line=n,
                resumed_at=self.resumed_at,
                asked=len(self.asked),
                held=len(self.held),
                waiting=len(self.pending),
                refused=sum(1 for v in self.results.values() if v.get("cls") == "refused"),
            )
            if self.mode == "reapprove" and self.resumed_at is not None and not self.reapproved:
                self.reapproved = True
                if ended := (yield from self._reapprove(i)):
                    return ended
            if self.mode == "plain":
                rc = self.receipts[n]
                order = {"line": n, **self._where(n), "qty": rc["qty"], "price": rc["unit_price"]}
                res = yield self.flow.act(A.place_order, **order, check=False)
            else:
                res = yield from self._look_then_order(i, n)
            if res is None:
                continue
            self.flow.note("place_order", res, n)
            self._seen_boot(res, i, n)
            self.results.setdefault(n, {})["how"] = res["how"]
        return None

    def _seen_boot(self, res: dict, i: int, n: int) -> None:
        """The first line done by another worker is where the run went on after a restart."""
        if res["boot"] != self.boot and self.resumed_at is None and i > 0:
            self.resumed_at = n
        self.boot = res["boot"]

    def _look_then_order(self, i: int, n: int) -> Steps[dict | None]:
        """Read the line again, then order it, or hand it to a person. None when no order was made here."""
        flow, rc = self.flow, self.receipts[n]
        off = yield flow.act(A.read_offer, line=n, purpose="pre_order", receipt=rc, **self._where(n))
        flow.note("read_offer:pre_order", off, n)
        self._seen_boot(off, i, n)
        gate = off.get("gate")
        cls = line_class(classify(rc, cast(Offer, off), rc["qty"]), gate)
        if cls == "refused":  # outside the approval: never sent
            self.results[n] = {"cls": "refused", "why": gate["rules"]}
            return None
        orders = rc.get("decision_orders")
        if orders is not None:  # decided in the whole-PO re-approval
            for o in orders:
                order = {"line": n, "dist": o["dist"], "qty": o["qty"], "price": o["unit_price"]}
                yield flow.act(A.place_order, **order, check=self.check)
            self.results[n] = {"cls": "decided", "how": "whole_po"}
            return None
        if cls == "changed":
            self._ask(n, off, gate=gate)
            self.results[n] = {"cls": "asked"}
            return None
        order = {"line": n, **self._where(n), "qty": rc["qty"], "price": off["unit_price"]}
        res = yield flow.act(A.place_order, **order, check=self.check)
        if res["how"] in ("expired", "reask"):  # Rulegate: the approval no longer covers it, ask the manager again
            self._ask(n, off, why=res["how"])
            self.results[n] = {"cls": "asked", "why": res["why"]}
            return None
        if res["how"] == "refused":  # outside every approval: never sent
            self.results[n] = {"cls": "refused", "why": res["why"]}
            return None
        if res["how"] == "unknown":  # sent, no answer, not found: the manager checks; only this line waits
            order = {"line": n, "dist": res["dist"], "qty": rc["qty"], "price": off["unit_price"]}
            self._child(confirm_order, n, "U", {**order, "res": res})
            self.results[n] = {"cls": "unknown"}
            return None
        self.results[n] = {"cls": cls}
        return res

    def _where(self, n: int) -> dict:
        """The supplier the line is approved at, when its approval names one."""
        dist = self.receipts[n].get("dist")
        return {"dist": dist} if dist else {}

    def _ask(self, n: int, off: dict, **more: object) -> None:
        self._child(ask_line, n, "L", {"line": n, "receipt": self.receipts[n], "offer": off, "attempt": 1, **more})

    def _child(self, child: Callable[..., Steps[dict]], n: int, letter: str, inp: dict) -> None:
        flow = self.flow
        self.asked.append(n)
        task = flow.ctx.call_child_workflow(child, input={**flow.base, **inp}, instance_id=f"{flow.id}-{letter}{n:03d}")
        self.pending.append(task)

    # --- mode 3: the whole PO goes back to the manager ------------------------------------------------

    def _reapprove(self, i: int) -> Steps[dict | None]:
        flow = self.flow
        fresh = {o["line"]: o for o in (yield from self._read_all(self.lines, "reapprove"))}
        left = [x["line"] for x in self.lines[i:]]
        rcs = self.receipts
        changed = [n for n in left if classify(rcs[n], cast(Offer, fresh[n]), rcs[n]["qty"]) == "changed"]
        if not changed:
            return None
        card = {
            "changed": changed,
            "now": {str(c): self._now(rcs[c], fresh[c]) for c in changed},
            "approved": {str(c): self.receipts[c] for c in changed},
        }
        every = [x["line"] for x in self.lines]
        full, before, approved = flow.feats["full-cost"], self.total, dict(rcs)
        to_order = {n: fresh[n] for n in left}
        asked = {n: self._renewed(rcs[n], fresh[n], None) if n in left or not full else rcs[n] for n in every}
        card |= compared(approved, asked, to_order)
        if full:  # what the whole order costs now, and the lines a minimum order makes larger
            card |= {"total": self._cost(asked), "minimum_orders": raised_lines(asked)}
            card["extra_usd"] = round(card["total"] - before, 2)
        yield flow.act(A.request_approval, event="po_reapproval", kind="reapprove", lines=every, card=card)
        ans = yield from flow.wait("po_reapproval")
        if ans is None or not signed_by(ans):  # ran out or refused: nothing more is ordered
            return (yield from self._ends("po_reapproval", ans))
        self.asked += every
        self.held = [n for n in left if n not in changed]
        for n in left if full else every:  # what is ordered already stays as it was approved
            self.receipts[n] = self._renewed(self.receipts[n], fresh[n], ans.get("decisions", {}).get(str(n)))
        new = [dict(self.receipts[n]) for n in every]
        by: dict[str, object] = {}
        if full:
            self.total, signed = self._cost(self.receipts), [ans.get("by") or MANAGER]
            if self.total > max(before, config.DIRECTOR_LIMIT):  # dearer than the director signed for (rule 8)
                event, card = "director_reapproval", {k: card[k] for k in ("changed", "minimum_orders")}
                card |= {"total": self.total, "extra_usd": round(self.total - before, 2)}
                card |= compared(approved, self.receipts, to_order)  # as the manager decided each line
                yield flow.act(
                    A.request_approval, event=event, kind="director", lines=every, level="director", card=card
                )
                ans = yield from flow.wait(event, escalate=DIRECTOR)
                if ans is None or not signed_by(ans):
                    return (yield from self._ends(event, ans))
                signed.append(ans.get("by") or DIRECTOR)
            else:  # no dearer: a second signature on the first total still covers it
                signed += self.signed[1:]
            by = {"approvers": signed, "po_total": self.total}
        yield flow.act(A.record_receipts, receipts=new, version=2, approver="purchasing manager (whole PO)", **by)
        return None

    @staticmethod
    def _cost(receipts: dict[int, Receipt]) -> float:
        """What the order costs as approved: a decided line's own orders, else its pieces at its price."""
        each = [(rc.get("approved_total"), rc["qty"] * rc["unit_price"]) for rc in receipts.values()]
        return round(sum(whole if decided is None else decided for decided, whole in each), 2)

    @staticmethod
    def _now(rc: Receipt, o: dict) -> dict:
        """What the whole-PO question shows for a changed line; the pieces too when the minimum order sets them."""
        pieces = rules.order_qty(o, rc.get("need") or rc["qty"])
        return {**o, "order_qty": pieces} if pieces != rc["qty"] else o

    @staticmethod
    def _renewed(rc: Receipt, o: dict, dec: dict | None) -> Receipt:
        """The line's approval at the prices the manager saw in the whole-PO question."""
        out = rc.copy()
        out["unit_price"] = o["unit_price"]
        out["fingerprint"] = o["fingerprint"]
        out["packaging"] = o["packaging"]
        out["moq"] = o["moq"]
        if "need" in rc:
            out["qty"] = rules.order_qty(o, rc["need"])
        if dec:
            orders = dec["orders"]
            out["decision"] = dec["id"]
            out["decision_orders"] = orders
            out["decision_dists"] = [x["dist"] for x in orders]
            out["approved_total"] = round(sum(x["qty"] * x["unit_price"] for x in orders), 6)
        return out

    # --- after the last line --------------------------------------------------------------------------

    def _status_after(self, phase: str, **more: object) -> None:
        n = len(self.lines)
        self.flow.status(phase=phase, ordered=n, total=n, resumed_at=self.resumed_at, **more)

    def wrap_up(self) -> Steps[dict]:
        flow = self.flow
        self._status_after("waiting_on_people" if self.pending else "reconcile", waiting=len(self.pending))
        decisions = (yield wf.when_all(self.pending)) if self.pending else []
        for d in decisions:
            self.results[d["line"]] = {**self.results.get(d["line"], {}), **d}
        rec = yield flow.act(A.reconcile)
        flow.note("reconcile", rec)
        if flow.crew and flow.inp["guard"]:
            yield from self._ask_about_acks(rec["flags"])
        build = None
        if flow.feats["clear-to-build"] and self.mode == "look_again":  # B: follow the deliveries
            self._status_after("tracking")
            build = yield flow.ctx.call_child_workflow(
                clear_to_build, input={**flow.base, "week": 0, "replans": {}}, instance_id=f"{flow.id}-ctb"
            )
        summary = {
            "instance": flow.id,
            "mode": self.mode,
            "lines": len(self.lines),
            "total_approved": self.total,
            "resumed_at": self.resumed_at,
            "asked_lines": self.asked,
            "held_lines": self.held,
            "reconcile": rec,
            "results": {str(k): v for k, v in self.results.items()},
            **({"package": self.package["hash"]} if self.package else {}),
            **({"build": build} if build else {}),
        }
        yield flow.act(A.finish, summary={k: summary[k] for k in ("resumed_at", "asked_lines")})
        self._status_after("done")
        return summary

    def _ask_about_acks(self, flags: list[dict]) -> Steps[None]:
        """The acknowledgement reader hands the line to the card writer: one card, one answer."""
        flow = self.flow
        asked: dict[int, int] = {}  # open answers so far, by line: two orders of one line can have two
        for f in flags:
            n = f["line"]
            if (f.get("why") != "above the approval" and "open" not in f) or n not in self.receipts:
                continue
            more = {}
            if "open" in f:  # only new histories have it, so a run that began on older code replays as it was
                asked[n] = asked.get(n, 0) + 1
                more = {"open": f["open"], "why": f["why"], "event": f"ack_review_{n}_open{asked[n]}"}
            c = yield flow.act(A.ack_card, line=n, receipt=self.receipts[n], ack=f["ack"], **more)
            flow.note("ack_card", c, n)
            self._status_after("waiting_on_people", waiting=1)
            got = yield from flow.wait(c["event"])
            said, mine = (got or {}).get("option", "expired"), self.results.setdefault(n, {})
            if "open" in f:
                mine.setdefault("open_answers", []).append(said)
            else:
                mine["ack_review"] = said
