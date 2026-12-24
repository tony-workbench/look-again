"""Activities after the orders are in: the weekly look at the deliveries, the manager's answer to a
late part, and the paid expedite (rule 9)."""

from __future__ import annotations

import time
from collections.abc import Iterable

import httpx

from . import activities_base as base
from . import config, graph, rules, safety, supplier, trace
from .bom import BOM, BY_LINE

ORDER_SHOWN = ("order_id", "dist", "qty", "received", "eta_week", "expedites", "unit_price")


def _deliveries(inp: dict, line: int | None, name: str) -> list[dict]:
    r = supplier.call(inp, "GET", "/deliveries", params={"po": inp["po"]}, line=line, name=name)
    return supplier.answer(r, supplier.DeliveriesAnswer)["orders"]


def _one_row_per_order(rows: Iterable[dict]) -> list[dict]:
    """Each delivery row is a cumulative snapshot, not a shipment delta."""
    unique: dict[tuple, dict] = {}
    for row in rows:
        key = (row["dist"], row["order_id"])
        if key in unique and unique[key] != row:
            raise RuntimeError(f"Conflicting delivery snapshots for {key}")
        unique[key] = row
    return list(unique.values())


def _enough_by(orders: list[dict], need: int) -> float:
    """The week the last piece the build needs arrives. More can be on order than it needs, when a supplier's
    minimum order is larger: the pieces to spare hold nothing up."""
    if sum(o["qty"] for o in orders) <= need:
        return max(o["eta_week"] for o in orders)
    come = [s for o in orders for s in o.get("shipments") or [{"week": o["eta_week"], "qty": o["qty"]}]]
    here = 0
    for s in sorted(come, key=lambda s: s["week"]):
        here += s["qty"]
        if here >= need:
            return s["week"]
    return max(o["eta_week"] for o in orders)


def _by_line(orders: list[dict], start: float) -> dict[int, dict]:
    by: dict[int, dict] = {}
    for o in orders:
        new = {"line": o["line"], "ordered": 0, "received": 0, "eta_week": 0.0, "orders": [], "slipped": False}
        x = by.setdefault(o["line"], new)
        x["ordered"] += o["qty"]
        x["received"] += o["received"]
        if o["received"] < o["qty"]:
            x["eta_week"] = max(x["eta_week"], o["eta_week"])
        x["orders"].append({k: o[k] for k in ORDER_SHOWN})
        x["slipped"] = x["slipped"] or o["slipped"]
    for x in by.values():
        x["still_to_come"] = x["ordered"] - x["received"]
        need = BY_LINE[x["line"]].qty
        if x["ordered"] > need:
            x["need"] = need
            x["eta_week"] = _enough_by([o for o in orders if o["line"] == x["line"]], need)
        x["late"] = x["received"] < min(need, x["ordered"]) and x["eta_week"] > start + 1e-9
    return by


def delivery_status(ctx: object, inp: dict) -> dict:
    """One weekly look at the PO's deliveries (B): per line what arrived, when the rest comes, and
    whether it comes after production starts (rule 9). Saved in Relate, where it becomes each
    supplier's delivery record for later approvals."""
    run_id, inst = base.ctxinfo(inp)
    base.kill_point(inp, f"ctb:{inp['week']}")
    orders = _one_row_per_order(_deliveries(inp, None, "delivery_status"))
    start = rules.RULESET["limits"]["build"]["start_week"]
    by = _by_line(orders, start)
    in_by = [_enough_by([o for o in orders if o["line"] == n], BY_LINE[n].qty) for n in by]
    week_now = max([o["week_now"] for o in orders] or [0.0])
    missing = [b.line for b in BOM if b.line not in by]
    buildable = min(by[b.line]["received"] // b.qty_per_bike if b.line in by else 0 for b in BOM)
    # Clear to build only when every line of the BOM has all its pieces in: a line never ordered,
    # skipped, or ordered short keeps the build waiting (an empty PO is not done).
    done = not missing and all(by[b.line]["received"] >= b.qty for b in BOM)
    with trace.span(run_id, inst, "relate", "save_deliveries", week=inp["week"]):
        graph.save_deliveries(inp["po"], orders, week_now, done)
    late = sorted(x["line"] for x in by.values() if x["late"])
    trace.emit(
        run_id,
        inst,
        "step",
        "delivery_status",
        week=inp["week"],
        week_now=week_now,
        late=late,
        lines_received=sum(1 for x in by.values() if x["still_to_come"] == 0),
        lines=len(by),
        bikes_buildable=buildable,
        missing=missing,
        done=done,
    )
    return {
        "week_now": week_now,
        "start_week": start,
        "parts_in_by_week": max(in_by or [0.0]),  # the last piece the build needs arrived, or will
        "lines": {str(k): v for k, v in by.items()},
        "late": late,
        "missing": missing,
        "bikes_buildable": buildable,
        "done": done,
        "boot": trace.BOOT,
    }


def record_replan(ctx: object, inp: dict) -> dict:
    """The manager's answer to a late part, with who signed: an expedite answer from someone whose
    authority covers it (rule 8) is what lets Rulegate allow the expedite (rule 9)."""
    run_id, inst = base.ctxinfo(inp)
    n, ch = inp["line"], inp["choice"]
    auth = rules.authority(inp["approvers"], ch.get("extra_usd") or 0.0)
    if inp.get("guard") and ch["id"] == "expedite" and auth == "ok":
        text = f"{' and '.join(inp['approvers'])}: expedite, USD {ch['extra_usd']}"
        rules.note(rules.db_for(run_id), "approve.expedite", rules.target(n), text, run_id, inst, n)
    trace.emit(
        run_id,
        inst,
        "relate",
        "save_replan",
        line=n,
        decision=ch["id"],
        approvers=inp["approvers"],
        authority=auth,
        extra_usd=ch.get("extra_usd"),
    )
    return {"authority": auth, "boot": trace.BOOT}


PAID = ("sent", "found_by_lookup", "confirmed_by_person")  # after one of these the supplier has charged it


class NothingToPay(RuntimeError):
    """While Stop held the request, the order was expedited by an earlier one or arrived; nothing was sent."""

    def __init__(self, how: str) -> None:
        super().__init__(how)
        self.how = how


class _Expedite:
    """One order to expedite. The supplier charges every request, so a request whose answer was lost is
    looked up, and after that the manager is asked, before anything is paid again. The same holds for one our
    own record says was paid while the supplier's page does not show it: the page may lag behind."""

    def __init__(self, inp: dict, order: dict) -> None:
        self.inp, self.line, self.id = inp, inp["line"], order["order_id"]
        self.run, self.inst = base.ctxinfo(inp)
        self.said = (inp.get("after_check") or {}).get(str(self.id))  # the manager's answer, used once
        self.confirmation = (inp.get("confirmation") or {}).get(str(self.id))  # the question it answers
        # A send that an earlier worker began and never saw answered counts as unanswered (its record says so).
        mine = [
            t
            for t in trace.read(self.run)
            if t["kind"] == "step" and t["name"] == "expedite" and t.get("order_id") == self.id
        ]
        ends = [t for t in mine if t.get("how") in ("sending", *PAID, "arrived_meanwhile")]
        last = ends[-1] if ends else {}
        self.unanswered = last.get("how") == "sending"
        self.paid = last if last.get("how") in PAID else None  # what our record says about the charge
        # The worker may have died after sending on this answer, before the engine had the result: used up then.
        if self.confirmation and any(t.get("confirmation") == self.confirmation for t in mine):
            self.said = None

    def step(self, how: str, *, reason: str | None = None, charged_usd: float | None = None) -> None:
        about = {"order_id": self.id, "how": how}
        if charged_usd is not None:
            about["charged_usd"] = charged_usd
        if how == "sending" and self.confirmation:
            about["confirmation"] = self.confirmation
        trace.emit(self.run, self.inst, "step", "expedite", line=self.line, reason=reason, **about)

    def ends(self, how: str, **facts: object) -> dict:
        self.step(how)
        return {"order_id": self.id, "how": how, **facts}

    def look(self) -> dict:
        now = _deliveries(self.inp, self.line, "expedite_lookup")
        return next(x for x in now if x["order_id"] == self.id)

    def settled(self) -> str | None:
        """Why there is nothing to pay for, or None: a delayed charge, or the parts, can land while Stop holds it."""
        now = self.look()
        if now["expedites"] > 0:
            return "found_by_lookup"
        return "arrived_meanwhile" if now["received"] >= now["qty"] else None

    def held(self) -> bool:
        return safety.wait_while_stopped(self.run, self.inst, "expedite", self.line)  # it spends money: Stop holds it

    def still_allowed(self) -> None:
        """Before every try, the ones after a wait too: Stop is off, and there is still something to pay for."""
        while self.held():
            if how := self.settled():
                raise NothingToPay(how)

    def nothing_to_pay(self, how: str) -> dict:
        return self.ends(how, **({"charged_usd": 0.0} if how == "arrived_meanwhile" else {}))

    def shown(self) -> bool:
        """Look the order up; after a send with no answer, or a charge the page does not show, look again a few times (1x, 2x, 4x the
        client timeout) before calling it lost: a slow expedite may still land (rule 9)."""
        for k in range((config.LATE_LANDING_RECHECKS if self.unanswered or self.paid else 0) + 1):
            if k:
                time.sleep(config.scaled(config.CLIENT_TIMEOUT_S) * 2 ** (k - 1))
            if self.look()["expedites"] > 0:
                return True
        return False

    def recorded(self) -> dict:
        """For the manager's question: the charge our own record has."""
        return {"recorded_usd": self.paid.get("charged_usd")} if self.paid else {}

    def run_it(self) -> dict:
        for _ in range(1 + config.RESENDS_BEFORE_HOLD):
            if self.shown():  # answer lost, or the worker died after sending
                return self.ends("found_by_lookup")
            if self.paid or (self.unanswered and self.inp.get("guard")):
                # Not found, but an expedite that got no answer can still land after the last lookup, and the
                # page can lag behind one that was paid: the manager checks with the supplier first. A resend
                # with no answer asks again.
                said, self.said = self.said, None
                if said != "resend":
                    ends = {None: "unknown", "found": "confirmed_by_person"}
                    # the question ran out: nothing more is paid
                    return self.ends(ends.get(said, "unknown_expired"), **self.recorded())
            if done := self.send():
                return done
        return {"order_id": self.id, "how": "no_answer"}

    def send(self) -> dict | None:
        """Pay for it, once. None when no answer came."""
        base.kill_point(self.inp, f"before_expedite:{self.line}")
        self.held()
        if how := self.settled():
            return self.nothing_to_pay(how)
        self.step("sending")
        self.paid = None
        try:
            r = supplier.call(
                self.inp,
                "POST",
                f"/orders/{self.id}/expedite",
                json={"fee_per_unit": self.inp["fee_per_unit"]},
                line=self.line,
                name="expedite",
                retry_timeouts=False,
                before_try=self.still_allowed,
            )
            charged = supplier.answer(r, supplier.ExpediteAnswer)["charged_usd"]
        except NothingToPay as e:
            return self.nothing_to_pay(e.how)
        except (httpx.TimeoutException, supplier.BadAnswer):
            # it may have landed: look it up, again and again, before anything else
            self.step("no_answer", reason="MUST_LOOKUP")
            self.unanswered = True
            return None
        self.step("sent", charged_usd=charged)
        base.kill_point(self.inp, f"after_expedite:{self.line}")
        return {"order_id": self.id, "how": "sent", "charged_usd": charged}


def expedite_order(ctx: object, inp: dict) -> dict:
    """Pay to expedite one line's open order (rule 9): Rulegate first, then a lookup, so an expedite
    whose answer was lost is never paid twice."""
    run_id, inst = base.ctxinfo(inp)
    n, out = inp["line"], []
    for o in inp["orders"]:
        if o["received"] >= o["qty"]:
            continue
        if inp.get("guard"):
            what, where = f"order {o['order_id']}", rules.target(n, o["dist"])
            v = rules.check(rules.db_for(run_id), "order.expedite", where, what, run_id, inst, n)
            if v["decision"] != "allow":
                out.append({"order_id": o["order_id"], "how": "refused", "rules": v["rules"]})
                continue
        with base.one_at_a_time(run_id, n, "expedite"):
            out.append(_Expedite(inp, o).run_it())
    return {"line": n, "orders": out, "boot": trace.BOOT}


def finish(ctx: object, inp: dict) -> dict:
    run_id, inst = base.ctxinfo(inp)
    trace.emit(run_id, inst, "step", "finish", summary=inp.get("summary"))
    return {"boot": trace.BOOT}
