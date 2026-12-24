"""The purchasing manager and the director of a recorded run, played by code and labelled so."""

from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING

import httpx

from . import config, graph, rules
from .bom import BY_LINE
from .log import error_code, log

if TYPE_CHECKING:
    from dapr.ext.workflow import DaprWorkflowClient

LOOK_EVERY_S = 0.1


def _cheapest(options: list[dict], otherwise: dict) -> dict:
    return min(options, key=lambda o: o["extra_usd"]) if options else otherwise


class Manager(threading.Thread):
    """Answers open questions after `delay` seconds. Policy: approve the PO; on a changed line pick the
    cheapest option that keeps the build on time; in a whole-PO re-approval decide every changed line
    the same way."""

    def __init__(
        self,
        client: DaprWorkflowClient,
        po: str,
        world: str,
        delay: float,
        log: list,
        decision_delay: float | None = None,
        phone: bool = False,
    ) -> None:
        super().__init__(daemon=True)
        self.phone = phone  # a person answers the changed-line questions on the phone inbox
        self.silent: set[str] = set()  # questions (events) the first approver never answers
        self.client, self.po, self.world, self.delay, self.log = client, po, world, delay, log
        self.decision_delay = delay if decision_delay is None else decision_delay
        self.stop = threading.Event()
        self.seen: dict[str, float] = {}

    def run(self) -> None:
        while not self.stop.is_set():
            try:
                for a in graph.asks_open(self.po):
                    if self._due(a):
                        self._try(a)
            except Exception as e:  # noqa: BLE001  keep playing; the run's result shows it
                self._failed("ask_read_failed", e)
            time.sleep(LOOK_EVERY_S)

    def _due(self, a: dict) -> bool:
        if self.phone and a["event"] in ("decision", "replan"):
            return False
        if a["event"] in self.silent and a.get("level") in ("manager", "director"):
            return False  # this approver does not answer; the question waits for the deputy
        first = self.seen.setdefault(a["id"], time.time())
        return time.time() - first >= (self.decision_delay if a["event"] == "decision" else self.delay)

    def _try(self, a: dict) -> None:
        try:
            self.answer(a)
        except Exception as e:  # noqa: BLE001  not delivered: the question stays open, try again
            self._failed("answer_not_delivered", e, undelivered=a["id"])

    def _failed(self, event: str, e: Exception, **facts: str) -> None:
        self.log.append({"ts": time.time(), **facts, "error": error_code(e)})
        log(event, "warning", po=self.po, code=error_code(e), **facts)

    def answer(self, a: dict) -> None:
        data = self._decide(a)
        if data is None:
            return
        data["by"] = rules.role(a.get("level"))  # who answers: the role the question waits for now
        self.client.raise_workflow_event(a["instance"], a["event"], data=data)
        graph.ask_answer(a["id"], data, f"simulated {data['by']}")
        row = {"ts": time.time(), "ask": a["id"], "event": a["event"], "lines": a["lines"], "answer": data}
        self.log.append({**row, "asked_at": self.seen[a["id"]]})

    def _decide(self, a: dict) -> dict | None:
        """The answer, or None for a question this manager leaves alone."""
        card, ev = a["card"], a["event"]
        if ev in ("po_approval", "director_approval", "director_line", "director_reapproval"):
            return {"approve": True}
        if ev == "decision":
            opts = card["options_full"]
            return {"option": _cheapest([o for o in opts if o["orders"] and o.get("on_time")], opts[0])["id"]}
        if ev == "replan":  # a part arrives after production starts: keep the start date if it can be bought
            opts = card["options_full"]
            return {"option": _cheapest([o for o in opts if o.get("on_time")], opts[-1])["id"]}
        if ev.startswith("ack_review_"):  # a price above the approval on the acknowledgement: dispute it
            return {"option": "dispute"}
        if ev.startswith("unknown_") and not self.phone:
            return self._look_in_the_book(a)
        if ev == "po_reapproval":
            return {"approve": True, "decisions": {str(c): self._whole_po(card, c) for c in card["changed"]}}
        return None

    def _look_in_the_book(self, a: dict) -> dict | None:
        """Did the order arrive? Only the simulated manager may read the simulator's own book. The worker
        still looks the order up at the supplier before every resend."""
        r = httpx.get(f"{config.DIST_URL}/admin/orders", params={"world": self.world})
        r.raise_for_status()
        orders = [o for o in r.json()["orders"] if o["po"] == self.po and o["line"] in a["lines"]]
        if a["event"].startswith("unknown_exp_"):
            matches = [o for o in orders if o["order_id"] == int(a["event"].split("_")[2])]
            if len(matches) != 1:
                return None
            found = matches[0]["expedites"] > 0
        else:
            matches = [o for o in orders if o["dist"] == a["card"]["order"]["dist"]]
            if len(matches) > 1:
                return None
            found = bool(matches)
        return {"option": "found" if found else "resend"}

    def _whole_po(self, card: dict, line: int) -> dict:
        """One changed line of a whole-PO re-approval: accept it, or buy what is short at the second supplier."""
        now, approved = card["now"][str(line)], card["approved"][str(line)]
        need, here = approved.get("need") or approved["qty"], approved.get("dist") or "dk"
        qty = rules.order_qty(now, need)
        if now["stock"] >= qty:
            return {"id": "accept", "orders": [{"dist": here, "qty": qty, "unit_price": now["unit_price"]}]}
        there = "alt" if here == "dk" else "dk"
        where = {"world": self.world, "mpn": BY_LINE[line].mpn, "dist": there}
        alt = httpx.get(f"{config.DIST_URL}/admin/offer", params=where).raise_for_status().json()
        from_here = now["stock"] if now["stock"] >= (now.get("moq") or 1) else 0
        rest = {"dist": there, "qty": rules.order_qty(alt, need - from_here), "unit_price": alt["unit_price"]}
        if not from_here:
            return {"id": f"alt_{there}", "orders": [rest]}
        return {
            "id": "split",
            "orders": [{"dist": here, "qty": from_here, "unit_price": now["unit_price"]}, rest],
        }
