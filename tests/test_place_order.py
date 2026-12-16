"""place_order acts on Rulegate's decision in the right order: the order is recorded in Rulegate before
the request goes out, a resend is looked up first (even when the approval has also run out), and an
approval that runs out while a breaker holds the order is not used. The supplier, Relate and the
breakers are replaced by stand-ins; Rulegate is a real in-memory store. No running services."""
import os
import tempfile
import time
from types import SimpleNamespace

os.environ.setdefault("LA_RUNS_DIR", tempfile.mkdtemp(prefix="la-test-"))

import pytest  # noqa: E402

from lookagain import activities as A, config, rules, safety  # noqa: E402

LIMITS = [{"dist": "dk", "qty": 500, "max_price": 10.5}]


@pytest.fixture
def world(monkeypatch):
    run = f"po-{time.time_ns()}"
    (config.RUNS / run).mkdir(parents=True)
    (config.RUNS / run / "live-i").touch()
    db = rules.connect(":memory:")
    w = SimpleNamespace(run=run, db=db, log=[], record=None, found=[], expires=time.time() + 3600, held=None)
    rules.note(db, "approve", rules.target(), "the manager approved the PO")

    monkeypatch.setattr(rules, "db_for", lambda run_id: db)
    real_note = rules.note
    monkeypatch.setattr(rules, "note", lambda d, kind, *a, **k: (w.log.append(("note", kind)), real_note(d, kind, *a, **k))[1])

    def receipt(po, line):
        return {"line": line, "unit_price": 10.0, "qty": 500, "ppv": 0.05, "limits": LIMITS, "expires": w.expires}
    g = SimpleNamespace(order_get=lambda po, line, dist: w.record, receipt=receipt,
                        budget=lambda po, line, dist: {"spent": 0, "approved": 1e9},
                        order_begin=lambda *a: w.log.append(("begin",)),
                        order_complete=lambda *a: w.log.append(("complete", a[-1])),
                        save_decision=lambda po, line, dist, v: w.log.append(("decision", v["decision"])),
                        link_order_decision=lambda *a: w.log.append(("linked",)))
    monkeypatch.setattr(A, "graph", g)

    def call(inp, method, url, *, line, name, **kw):
        w.log.append((method, name))
        if method == "GET":
            return SimpleNamespace(json=lambda: {"orders": w.found})
        return SimpleNamespace(json=lambda: {"order_id": 7, "backorder": 0, "charged_unit_price": 10.0, "status": "accepted"})
    monkeypatch.setattr(A, "_call", call)

    def before_order(*a):
        if w.held:
            w.held()
    monkeypatch.setattr(safety, "before_order", before_order)
    monkeypatch.setattr(safety, "wait_while_stopped", lambda *a, **k: None)
    monkeypatch.setattr(safety, "sent", lambda run_id: None)
    monkeypatch.setattr(config, "LATE_LANDING_RECHECKS", 0)
    return w


def order(w):
    return A.place_order(None, {"run": w.run, "instance": "i", "po": "PO", "line": 7, "dist": "dk",
                                "qty": 500, "price": 10.0, "check": True, "guard": True})


def test_the_order_is_recorded_in_rulegate_before_it_goes_out(world):
    assert order(world)["how"] == "sent"
    steps = [s for s in world.log if s[0] in ("note", "POST", "decision", "linked")]
    assert steps == [("decision", "allow"), ("note", "order.place"), ("POST", "submit_order"), ("linked",)]


def supplier_order(**changes):
    return {"status": "accepted", "order_id": 5, "qty": 500, "unit_price": 10.0, "backorder": 0,
            "charged_unit_price": 10.0, "line": 7, "mpn": A.BY_LINE[7].mpn, "dist": "dk",
            "customer_ref": "PO-L007-dk", **changes}


@pytest.mark.parametrize("change", [{"qty": 499}, {"customer_ref": "foreign"}, {"mpn": "wrong"},
                                   {"dist": "other"}, {"line": 8}, {"status": "cancelled"}, {"order_id": -1}])
def test_conflicting_receipt_cannot_complete_or_resend(world, change):
    world.record = {"status": "sent", "order_id": None, "qty": 500}
    world.found = [supplier_order(**change)]
    with pytest.raises(RuntimeError, match="manual reconciliation"):
        order(world)
    assert not any(step[0] in ("POST", "complete") for step in world.log)


def test_two_supplier_orders_stop_even_a_manager_resend(world):
    world.found = [supplier_order(), supplier_order(order_id=6)]
    with pytest.raises(RuntimeError, match="multiple supplier orders"):
        answered(world, "resend")
    assert world.log == [("GET", "lookup_order")]


def test_previous_lookup_cannot_authorize_a_blind_resend(world):
    world.record = {"status": "sent", "qty": 500}
    rules.note(world.db, "order.lookup", rules.target(7, "dk"), "not found before crash")
    world.found = [supplier_order()]
    assert order(world)["how"] == "found_by_lookup"
    assert ("POST", "submit_order") not in world.log


def test_processing_then_empty_is_not_a_safe_miss(world, monkeypatch):
    world.record = {"status": "sent", "qty": 500}
    replies = iter([[{"line": 7, "dist": "dk", "status": "processing", "order_id": -1}], []])

    def lookup(inp, method, url, **kwargs):
        assert method == "GET"
        return SimpleNamespace(json=lambda: {"orders": next(replies)})

    monkeypatch.setattr(A, "_call", lookup)
    monkeypatch.setattr(config, "PROCESSING_WAIT_S", 0)
    with pytest.raises(RuntimeError, match="processing order disappeared"):
        order(world)
    from lookagain import replay
    report = replay.check(world.run)
    assert not report["ok"] and report["lookup_conflicts"] == ["line 7: processing order disappeared"]


def test_processing_order_disappears_after_restart(world):
    world.record = {"status": "processing", "qty": 500}
    with pytest.raises(RuntimeError, match="processing order disappeared"):
        order(world)
    assert ("POST", "submit_order") not in world.log


def test_a_half_written_order_is_looked_up_before_anything_else(world):
    world.record = {"status": "sent", "order_id": None, "qty": 500}
    world.found = [supplier_order()]
    assert order(world)["how"] == "found_by_lookup"
    assert ("POST", "submit_order") not in world.log


def test_an_expired_approval_does_not_skip_the_lookup_of_a_half_written_order(world):
    world.record, world.expires = {"status": "sent", "order_id": None, "qty": 500}, time.time() - 1
    world.found = [supplier_order()]
    assert order(world)["how"] == "found_by_lookup"   # found, so nothing goes back to the manager
    assert ("GET", "lookup_order") in world.log and ("POST", "submit_order") not in world.log


def test_an_approval_that_runs_out_while_a_breaker_holds_the_order_is_not_used(world, monkeypatch):
    later = time.time() + 7200
    world.held = lambda: monkeypatch.setattr(rules.time, "time", lambda: later)   # held two hours
    assert order(world)["how"] == "expired"
    assert ("POST", "submit_order") not in world.log


def _no_answer_first(world, monkeypatch, times=1):
    """The first `times` sends get no answer."""
    import httpx
    real_call, posts = A._call, []

    def flaky(inp, method, url, **kw):
        if method == "POST":
            posts.append(1)
            if len(posts) <= times:
                world.log.append(("POST", "timeout"))
                A.trace.emit(inp["run"], "i", "tool", "submit_order", line=kw["line"], status="timeout")   # as _call records it
                raise httpx.ReadTimeout("no answer")
        return real_call(inp, method, url, **kw)
    monkeypatch.setattr(A, "_call", flaky)


def answered(w, option, confirmation=None):
    """place_order again, after the manager's answer on the card."""
    return A.place_order(None, {"run": w.run, "instance": "i", "po": "PO", "line": 7, "dist": "dk", "qty": 500,
                                "price": 10.0, "check": True, "guard": True, "after_check": option,
                                "confirmation": confirmation})


def test_an_unanswered_send_that_is_not_found_goes_to_the_manager_and_is_not_resent(world, monkeypatch):
    _no_answer_first(world, monkeypatch)
    got = order(world)
    assert got["how"] == "unknown" and got["order_id"] is None
    sends = [s for s in world.log if s[0] == "POST" or s == ("GET", "lookup_order")]
    assert sends == [("POST", "timeout"), ("GET", "lookup_order")]   # one send, one lookup, then a card


def test_after_the_manager_says_send_again_it_is_looked_up_checked_and_sent_once(world, monkeypatch):
    _no_answer_first(world, monkeypatch)
    order(world)
    world.record = {"status": "sent", "order_id": None, "qty": 500}   # the half-written record from the first send
    assert answered(world, "resend")["how"] == "sent_after_lookup"
    sends = [s for s in world.log if s[0] == "POST" or s == ("GET", "lookup_order")]
    assert sends == [("POST", "timeout"), ("GET", "lookup_order"), ("GET", "lookup_order"), ("POST", "submit_order")]


def test_an_order_that_lands_while_the_manager_checks_is_found_and_not_sent_twice(world, monkeypatch):
    _no_answer_first(world, monkeypatch)
    order(world)
    world.record = {"status": "sent", "order_id": None, "qty": 500}
    world.found = [supplier_order()]
    assert answered(world, "resend")["how"] == "found_by_lookup"
    assert world.log.count(("POST", "submit_order")) == 0


def test_when_the_supplier_says_it_has_the_order_nothing_is_sent(world, monkeypatch):
    _no_answer_first(world, monkeypatch)
    order(world)
    assert answered(world, "found")["how"] == "confirmed_by_person"
    assert world.log.count(("POST", "submit_order")) == 0


def test_an_approval_that_runs_out_while_the_manager_checks_stops_the_resend(world, monkeypatch):
    _no_answer_first(world, monkeypatch)
    order(world)
    world.record, world.expires = {"status": "sent", "order_id": None, "qty": 500}, time.time() - 1
    assert answered(world, "resend")["how"] == "expired"
    assert world.log.count(("POST", "submit_order")) == 0   # only the first, unanswered send went out


def test_a_supplier_that_changed_price_or_stock_refuses_and_the_line_goes_back_to_the_manager(world, monkeypatch):
    import httpx
    sent = []

    def call(inp, method, url, *, line, name, **kw):
        sent.append(kw.get("json"))
        req = httpx.Request("POST", "http://s/orders")
        raise httpx.HTTPStatusError("409", request=req, response=httpx.Response(409, json={"unit_price": 36.0, "stock": 1}, request=req))
    monkeypatch.setattr(A, "_call", call)
    got = order(world)
    assert got["how"] == "reask" and got["order_id"] is None and "36.0" in got["why"]
    assert sent[0]["max_unit_price"] == 10.5 and sent[0]["backorder_ok"] is False   # the approval's conditions go with it


def test_without_rulegate_a_supplier_that_never_answers_is_not_resent_for_ever(world, monkeypatch):
    import httpx

    def silent(inp, method, url, **kw):
        if method == "POST":
            A.trace.emit(inp["run"], "i", "tool", "submit_order", line=kw["line"], status="timeout")
            raise httpx.ReadTimeout("no answer")
        return SimpleNamespace(json=lambda: {"orders": []})
    monkeypatch.setattr(A, "_call", silent)
    with pytest.raises(RuntimeError, match="none landed"):
        A.place_order(None, {"run": world.run, "instance": "i", "po": "PO", "line": 7, "dist": "dk",
                             "qty": 500, "price": 10.0, "check": True, "guard": False})


def test_an_unanswered_expedite_goes_to_the_manager_and_is_not_paid_twice(world, monkeypatch):
    import httpx
    state = {"expedites": 0}
    posts = []

    def call(inp, method, url, *, line, name, **kw):
        if method == "POST":
            posts.append(url)
            raise httpx.ReadTimeout("no answer")   # it lands, but the answer is lost
        return SimpleNamespace(json=lambda: {"orders": [{"order_id": 1, "qty": 10, "received": 0, **state}]})
    monkeypatch.setattr(A, "_call", call)
    rules.note(world.db, "approve.expedite", rules.target(7, "dk"), "the manager agreed to expedite line 7")
    inp = {"run": world.run, "instance": "i", "po": "PO", "line": 7, "guard": True, "fee_per_unit": 1.0,
           "orders": [{"order_id": 1, "qty": 10, "received": 0, "dist": "dk"}]}
    assert A.expedite_order(None, inp)["orders"][0]["how"] == "unknown" and len(posts) == 1
    state["expedites"] = 1   # it shows up while the manager asks the supplier
    assert A.expedite_order(None, {**inp, "after_check": {"1": "resend"}})["orders"][0]["how"] == "found_by_lookup"
    assert len(posts) == 1
    state["expedites"] = 0
    assert A.expedite_order(None, {**inp, "after_check": {"1": "found"}})["orders"][0]["how"] == "confirmed_by_person"
    assert len(posts) == 1


def test_lost_sends_trip_the_breaker_despite_successful_reads(world, monkeypatch):
    _no_answer_first(world, monkeypatch, times=3)
    trips = []
    monkeypatch.setattr(safety, "trip", lambda run, inst, breaker, reason, **kw: trips.append(breaker))
    assert order(world)["how"] == "unknown"
    world.record = {"status": "sent", "qty": 500}
    assert answered(world, "resend")["how"] == "unknown"
    assert not trips
    assert answered(world, "resend", "unknown_7_dk_1")["how"] == "unknown"
    assert trips == ["supplier_errors"]
    # A kill inside trip() causes the same activity to be delivered again.
    assert answered(world, "resend", "unknown_7_dk_1")["how"] == "unknown"
    assert answered(world, "resend", "unknown_7_dk_2")["how"] == "sent_after_lookup"
    assert world.log.count(("POST", "submit_order")) == 1


def test_expedite_lands_while_paused_before_payment(world, monkeypatch):
    # A delayed first charge becomes visible only on the last read after Resume.
    counts = iter([0, 1])

    def call(inp, method, url, **kwargs):
        assert method == "GET", "already charged while paused"
        order = {"order_id": 1, "qty": 10, "received": 0, "expedites": next(counts)}
        return SimpleNamespace(json=lambda: {"orders": [order]})

    monkeypatch.setattr(A, "_call", call)
    rules.note(world.db, "approve.expedite", rules.target(7, "dk"), "expedite line 7")
    inp = {"run": world.run, "instance": "i", "po": "PO", "line": 7, "guard": True, "fee_per_unit": 1.0,
           "orders": [{"order_id": 1, "qty": 10, "received": 0, "dist": "dk"}]}
    assert A.expedite_order(None, inp)["orders"] == [{"order_id": 1, "how": "found_by_lookup"}]
