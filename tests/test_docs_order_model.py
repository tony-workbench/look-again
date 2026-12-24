"""One order line as a state model (docs/design/order-life-cycle.md), checked two ways.

1. Every state the model can reach is visited (breadth first, so the first bad path found is a shortest
   one): never two orders for one line, and always a way to the end. Then each assumption is taken away
   in turn and the search must find what goes wrong; a model that cannot fail would prove nothing.
2. The real place_order is run through every short script of the same events: a send that is answered,
   lands without an answer, is lost, is refused, or lands late; a kill before or after it; and the
   manager's answer afterwards.

The search is plain Python, not a proof tool; it covers one line, up to three sends and any number of kills.
"""

import itertools
import time
from collections import deque
from typing import NamedTuple

import httpx
import pytest

from lookagain import activities as A
from lookagain import activities_base, activities_order, config, graph, rules, safety, supplier

MAX_SENDS = 3


class S(NamedTuple):
    """What decides the next step of one line."""

    phase: str = "start"  # start, ready (allowed and recorded), waiting (sent), asked, closed
    record: str = "none"  # in Relate: none, sent, done
    orders: int = 0  # in the supplier's book
    flying: int = 0  # requests that went out and have neither landed nor been lost
    answer: str = ""  # the manager's, about an order with no answer: "", found, resend
    approved: bool = True
    sends: int = 0


class Rules(NamedTuple):
    lookup: bool = True  # an order record without a result is looked up before anything is sent
    lands_in_time: bool = True  # no request lands after the last lookup has found nothing
    manager_knows: bool = True  # "send again" is only said when the supplier has nothing and nothing is on its way


def start(s: S, r: Rules):
    """place_order from its first line up to the point where the request may go out."""
    if s.record == "done":
        yield "already confirmed", s._replace(phase="closed")
        return
    if s.answer == "found":
        yield "a person confirmed it", s._replace(phase="closed", record="done")
        return
    if r.lookup and (s.record == "sent" or s.answer):
        if s.orders:
            yield "found by lookup", s._replace(phase="closed", record="done")
            return
        if r.lands_in_time and s.flying:
            return  # the lookups are still going on
    if not s.approved:
        yield "back to the manager: signed again", s._replace(approved=True)
        yield "back to the manager: not ordered", s._replace(phase="closed")
        return
    yield "allowed and recorded", s._replace(phase="ready", record="sent")


def steps(s: S, r: Rules):
    if s.flying:  # the network, at any time
        yield "request lands", s._replace(flying=s.flying - 1, orders=s.orders + 1)
        yield "request is lost", s._replace(flying=s.flying - 1)
    if s.phase == "closed":
        return
    if s.approved and s.phase != "waiting":
        yield "approval runs out or the offer changes", s._replace(approved=False)
    if s.phase == "start":
        yield from start(s, r)
    elif s.phase == "ready":
        yield "worker killed", s._replace(phase="start")
        if s.sends < MAX_SENDS:
            yield "send", s._replace(phase="waiting", flying=s.flying + 1, sends=s.sends + 1)
    elif s.phase == "waiting":
        yield "worker killed", s._replace(phase="start")
        if s.orders:  # the answer, or a lookup after the time ran out
            yield "supplier confirms", s._replace(phase="closed", record="done", answer="")
        if s.flying:
            yield "supplier refuses", s._replace(phase="start", flying=s.flying - 1, approved=False, answer="")
        if not s.orders and not (r.lands_in_time and s.flying):
            yield "no answer, not found", s._replace(phase="asked", answer="")
    elif s.phase == "asked":
        if s.orders or not r.manager_knows:
            yield "manager: the supplier has it", s._replace(phase="start", answer="found")
        if not (r.manager_knows and (s.orders or s.flying)):
            yield "manager: send again", s._replace(phase="start", answer="resend")
        yield "nobody answers", s._replace(phase="closed")


ALL_KEPT = Rules()


def explore(r: Rules = ALL_KEPT):
    """Every reachable state with the step that led to it, and the steps between them."""
    came: dict = {S(): None}
    after: dict = {}
    todo = deque([S()])
    while todo:
        s = todo.popleft()
        after[s] = [n for _, n in steps(s, r)]
        for name, n in steps(s, r):
            if n not in came:
                came[n] = (s, name)
                todo.append(n)
    return came, after


def path_to(came: dict, s: S) -> list[str]:
    out = []
    while came[s]:
        s, name = came[s]
        out.append(name)
    return out[::-1]


def test_no_reachable_state_holds_two_orders_or_a_confirmation_without_one():
    came, _ = explore()
    assert len(came) > 60  # the search went somewhere
    for s in came:
        assert s.orders <= 1, path_to(came, s)
        if s.record == "done":
            assert s.orders == 1, path_to(came, s)


def test_no_send_goes_out_without_an_approval_or_while_the_supplier_has_the_order():
    came, _ = explore()
    for s in came:
        for name, n in steps(s, Rules()):
            if name == "allowed and recorded":
                assert s.approved and not s.orders, path_to(came, s)
            if name == "send":
                assert n.record == "sent" and not s.orders, path_to(came, s)


def test_every_state_can_reach_the_end():
    came, after = explore()
    before: dict = {}
    for s, nexts in after.items():
        for n in nexts:
            before.setdefault(n, []).append(s)
    ends = {s for s in came if s.phase == "closed"}
    todo = list(ends)
    while todo:
        for s in before.get(todo.pop(), []):
            if s not in ends:
                ends.add(s)
                todo.append(s)
    assert ends == set(came)


@pytest.mark.parametrize("without", ["lookup", "lands_in_time"])
def test_without_the_lookup_or_with_a_very_late_request_there_are_two_orders(without):
    came, _ = explore(Rules()._replace(**{without: False}))
    twice = [s for s in came if s.orders > 1]
    assert twice, f"the promise does not rest on {without}"
    assert path_to(came, twice[0]).count("send") == 2


def test_a_manager_who_is_wrong_can_leave_a_line_unordered_but_never_ordered_twice():
    came, _ = explore(Rules(manager_knows=False))
    assert max(s.orders for s in came) == 1
    assert any(s.record == "done" and not s.orders for s in came)


# --- the real place_order, through the same events -----------------------------------------------

LINE = 7


class Killed(Exception):
    pass


class World:
    """The supplier's book and the run's order record; `plan` says what happens to each send."""

    def __init__(self, plan, kills):
        self.plan, self.kills = list(plan), list(kills)
        self.book, self.late, self.very_late, self.record, self.sends = [], [], [], None, 0

    def land(self, body):
        order = {k: body[k] for k in ("line", "dist", "mpn", "qty", "customer_ref", "unit_price")}
        n = 100 + len(self.book)
        paid = {"charged_unit_price": body["unit_price"], "backorder": 0, "ship_now": body["qty"], "lead_weeks": 0}
        self.book.append({**order, **paid, "order_id": n, "status": "accepted"})
        return self.book[-1]

    def call(self, inp, method, url, *, line, name, json=None, **_kw):
        if method == "GET":
            seen = list(self.book)
            if self.late:  # not there at this lookup, there at the next
                self.land(self.late.pop())
            return answer({"orders": seen})
        for body in self.very_late:  # the first request arrives after all, behind the second
            self.land(body)
        self.sends, self.very_late = self.sends + 1, []
        said = self.plan.pop(0) if self.plan else "answered"
        what, killed = said.removesuffix(", killed"), said.endswith(", killed")
        if what == "refused":
            r = answer({"unit_price": 12.0, "stock": 3}, 409)
            raise httpx.HTTPStatusError("409", request=r.request, response=r)
        if what == "late":
            self.late.append(json)
        elif what == "very late":
            self.very_late.append(json)
        elif what != "lost":
            placed = self.land(json)
            if what == "answered":
                return answer(placed)
        if killed:
            raise Killed("while waiting for the answer")
        raise httpx.ReadTimeout("no answer")

    def kill_point(self, inp, where):
        if self.kills and where.startswith(self.kills[0]):
            self.kills.pop(0)
            raise Killed(where)

    def complete(self, po, line, dist, ref, res, qty, price, how):
        self.record = {"status": "confirmed", "order_id": res["order_id"], "qty": qty}


def answer(body, status=200):
    return httpx.Response(status, json=body, request=httpx.Request("GET", "http://supplier"))


@pytest.fixture
def play(monkeypatch):
    """Runs one line to its end: a killed worker starts again with the same input, and a line whose order
    has no answer asks the manager, who looks into the supplier's book."""
    monkeypatch.setattr(safety, "before_order", lambda *a: None)
    monkeypatch.setattr(safety, "wait_while_stopped", lambda *a, **k: None)
    monkeypatch.setattr(safety, "sent", lambda run: None)
    monkeypatch.setattr(safety, "trip", lambda *a, **k: None)
    monkeypatch.setattr(config, "LATE_LANDING_RECHECKS", 1)
    monkeypatch.setattr(config, "CLIENT_TIMEOUT_S", 0.0)
    limits = [{"dist": "dk", "qty": 500, "max_price": 10.5}]
    receipt = {
        "line": LINE,
        "unit_price": 10.0,
        "qty": 500,
        "ppv": 0.05,
        "limits": limits,
        "expires": time.time() + 3600,
    }
    monkeypatch.setattr(graph, "receipt", lambda po, line: receipt)
    monkeypatch.setattr(graph, "budget", lambda *a: {"spent": 0, "approved": 1e9})
    monkeypatch.setattr(graph, "save_decision", lambda *a: None)
    monkeypatch.setattr(graph, "link_order_decision", lambda *a: None)

    def run(plan=(), kills=(), check=True, guard=True):
        w, name = World(plan, kills), f"model-{time.time_ns()}"
        (config.RUNS / name).mkdir(parents=True)
        (config.RUNS / name / "live-i").touch()
        db = rules.connect(":memory:")
        rules.note(db, "approve", rules.target(), "the manager approved the PO")
        monkeypatch.setattr(rules, "db_for", lambda run_id: db)
        monkeypatch.setattr(graph, "order_get", lambda *a: w.record)
        monkeypatch.setattr(
            graph, "order_begin", lambda *a: setattr(w, "record", {"status": "sent", "order_id": None, "qty": 500})
        )
        monkeypatch.setattr(graph, "order_complete", w.complete)
        monkeypatch.setattr(supplier, "call", w.call)
        monkeypatch.setattr(activities_base, "kill_point", w.kill_point)
        inp = {"run": name, "instance": "i", "po": "PO", "line": LINE, "dist": "dk", "qty": 500, "price": 10.0}
        inp |= {"check": check, "guard": guard}
        for turn in range(8):
            try:
                res = A.place_order(None, inp)
            except Killed:
                continue
            if res["how"] != "unknown":
                return w, res
            has_it = bool(w.book or w.late)
            inp = {**inp, "after_check": "found" if has_it else "resend", "confirmation": f"c{turn}"}
        raise AssertionError(f"no end after 8 turns: {plan} {kills}")

    return run


SENDS = ("answered", "unanswered", "lost", "late", "refused", "unanswered, killed", "lost, killed", "late, killed")
KILLS = ((), ("before_send",), ("after_send",), ("before_send", "after_send"), ("after_send", "before_send"))


@pytest.mark.parametrize("kills", KILLS, ids=lambda k: "+".join(k) or "no kill")
def test_the_real_code_never_orders_twice_in_any_short_script(play, kills):
    for plan in itertools.product(SENDS, repeat=2):
        w, res = play(plan, kills)
        said = f"{plan} {kills}: {res}"
        assert len(w.book) + len(w.late) <= 1, said
        if res["how"] == "reask":  # refused by the supplier: nothing ordered, a person decides
            assert not w.book, said
        else:
            assert len(w.book) + len(w.late) == 1, said


@pytest.mark.parametrize(
    ("check", "guard", "orders"), [(False, False, 2), (True, False, 1), (False, True, 2), (True, True, 1)]
)
def test_the_lookup_not_the_rules_alone_keeps_a_killed_line_at_one_order(play, check, guard, orders):
    """The order landed, the worker died before it could write that down, and the line runs again, with
    the lookup and the rules each switched on and off."""
    w, _ = play(["answered"], ["after_send"], check=check, guard=guard)
    assert len(w.book) == orders


def test_the_known_gap_a_request_that_lands_after_the_last_lookup(play):
    """The worker dies with its request on the way, the lookups find nothing, and the request lands when the
    second one is already out. This supplier has no idempotency key, so nothing on our side can see it."""
    w, res = play(["very late, killed", "answered"])
    assert (len(w.book), res["how"]) == (2, "sent_after_lookup")


def test_the_supplier_order_in_these_scripts_passes_the_real_receipt_check():
    w = World([], [])
    body = {"line": LINE, "dist": "dk", "mpn": "x", "qty": 5, "customer_ref": "r", "unit_price": 1.0}
    row = w.land(body)
    assert activities_order.receipt_conflict([row], {k: body[k] for k in ("line", "dist", "mpn", "qty")}) is None
