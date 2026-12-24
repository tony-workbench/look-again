"""One supplier call: its waits, its limit in time, and what it does with an answer that does not fit."""

import json
import threading
import time

import httpx
import pytest

from lookagain import activities_base, activities_order, config, run_clock, safety, supplier, trace


class Clock:
    def __init__(self):
        self.now, self.waits = 0.0, []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.waits.append(round(seconds, 3))
        self.now += seconds


@pytest.fixture
def world(monkeypatch):
    """The supplier's answers in order: a status, a (status, headers) pair or "timeout"."""
    clock, kept = Clock(), []
    monkeypatch.setattr(supplier, "time", clock)
    monkeypatch.setattr(supplier, "jitter", lambda: 0.0)
    monkeypatch.setattr(config, "TIME_SCALE", 1.0)
    monkeypatch.setattr(activities_base, "ctxinfo", lambda inp: ("r", "i"))
    monkeypatch.setattr(trace, "emit", lambda run, inst, kind, name, **f: kept.append((kind, f)) or {})

    class Http:
        def __init__(self, steps):
            self.steps, self.asked = iter(steps), []

        def request(self, method, url, **kw):
            self.asked.append(kw)
            step = next(self.steps)
            clock.now += 0.1
            if isinstance(step, httpx.TransportError):
                raise step
            if step == "timeout":
                raise httpx.ReadTimeout("slow")
            code, headers = step if isinstance(step, tuple) else (step, {})
            return httpx.Response(code, headers=headers, json={}, request=httpx.Request(method, "http://s" + url))

    def go(*steps, **options):
        h = Http(options.pop("steps", steps))
        monkeypatch.setattr(supplier, "http", lambda: h)
        options = {"line": 1, "name": "read_offer", **options}
        return supplier.call({"world": "w", "guard": options.pop("guard", False)}, "GET", "/x", **options)

    go.clock, go.kept = clock, kept
    return go


def test_mixed_failures_are_waited_out_in_one_call(world):
    assert world("timeout", 503, (429, {"Retry-After": "4"}), 503, 200).status_code == 200
    assert world.clock.waits == [1.0, 1.0, 4.0, 2.0]
    assert [f["reason"] for kind, f in world.kept if kind == "retry"] == ["UNAVAILABLE", "RATE_LIMIT", "UNAVAILABLE"]


def test_the_waits_grow_and_stop_at_thirty_seconds(world, monkeypatch):
    monkeypatch.setattr(config, "UNAVAILABLE_RETRIES", 8)
    assert world(*[503] * 8, 200).status_code == 200
    assert world.clock.waits == [1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0, 30.0]


def test_the_supplier_can_say_how_long(world):
    world((503, {"Retry-After": "7"}), 200)
    world((503, {"Retry-After": "900"}), 200)
    assert world.clock.waits == [7.0, 30.0]


def test_each_wait_gets_some_chance_so_parallel_reads_spread_out(world, monkeypatch):
    monkeypatch.setattr(supplier, "jitter", lambda: 0.5)
    world(503, 200)
    assert world.clock.waits == [1.5]
    monkeypatch.undo()
    assert len({supplier.jitter() for _ in range(5)}) == 5 and all(0 <= supplier.jitter() <= 1 for _ in range(20))


def test_too_many_requests_ends_with_the_calls_own_time(world):
    counted = []
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(safety, "supplier_call", lambda ok, *a: counted.append(ok))
        with pytest.raises(httpx.HTTPStatusError):
            world(*[(429, {"Retry-After": "100"})] * 50, guard=True)
    assert world.clock.now <= config.SUPPLIER_CALL_LIMIT_S and counted == [False]


def test_timeouts_are_tried_again_only_for_a_read(world):
    with pytest.raises(httpx.TimeoutException):
        world(*["timeout"] * 9)
    assert len(world.clock.waits) == config.TIMEOUT_RETRIES
    world.clock.waits.clear()
    with pytest.raises(httpx.TimeoutException):
        world("timeout", 200, retry_timeouts=False)
    assert not world.clock.waits


def test_a_slow_answer_is_in_the_log(world, monkeypatch, capsys):
    monkeypatch.setattr(config, "SLOW_CALL_S", 0.05)
    monkeypatch.setattr(config, "SLOW_CALL_LEAST_S", 0.05)
    world(200)
    row = json.loads(capsys.readouterr().err.splitlines()[-1])
    assert row["event"] == "slow_supplier_call" and row["ms"] == 100


@pytest.mark.parametrize("body", [{}, {"orders": [{"order_id": 1}]}, {"orders": None}])
def test_an_answer_that_does_not_fit_names_the_field(body):
    with pytest.raises(supplier.BadAnswer, match="orders"):
        supplier.answer(httpx.Response(200, json=body), supplier.LookupAnswer)
    with pytest.raises(supplier.BadAnswer, match="not JSON"):
        supplier.answer(httpx.Response(200, text="<html>"), supplier.LookupAnswer)


def test_an_unreadable_answer_to_an_order_is_looked_up_never_sent_again(monkeypatch):
    calls = []

    def call(inp, method, url, *, line, name, **kw):
        calls.append(name)
        if name == "submit_order":
            return httpx.Response(200, text="<html>gateway</html>")
        o = {"status": "accepted", "order_id": 5, "qty": 10, "unit_price": 1.0, "backorder": 0}
        who = {"customer_ref": "PO-L007-dk", "line": 7, "dist": "dk", "mpn": activities_order.BY_LINE[7].mpn}
        return httpx.Response(200, json={"orders": [{**o, **who, "charged_unit_price": 1.0}]})

    run = f"bad-{time.time_ns()}"
    (config.RUNS / run).mkdir(parents=True)
    (config.RUNS / run / "live-i").touch()
    monkeypatch.setattr(supplier, "call", call)
    monkeypatch.setattr(activities_order.graph, "order_complete", lambda *a: None)
    inp = {"run": run, "instance": "i", "po": "PO", "line": 7, "qty": 10, "price": 1.0, "check": False}
    out = activities_order.place_order(None, inp)
    assert calls == ["submit_order", "lookup_order"] and out["how"] == "found_by_lookup"


def test_a_call_never_outlives_its_run(tmp_path, monkeypatch):
    monkeypatch.setattr(run_clock.config, "RUNS", tmp_path)
    assert run_clock.clamp("r", 50) == 50  # no mark: no limit
    (tmp_path / "r").mkdir()
    mark = tmp_path / "r" / "live-i"
    mark.touch()
    assert run_clock.clamp("r", 50) == 50
    monkeypatch.setattr(run_clock, "RUN_LIMIT_S", 20)
    assert 15 < run_clock.clamp("r", 50) <= 20
    monkeypatch.setattr(run_clock, "RUN_LIMIT_S", -1)
    with pytest.raises(run_clock.RunOver):
        run_clock.clamp("r", 50)


def test_four_workers_with_the_same_order_at_the_same_moment_send_it_once(monkeypatch):
    """The engine can hand the same activity out again while the first one is still at work."""
    from lookagain import graph, rules

    run = f"two-{time.time_ns()}"
    (config.RUNS / run).mkdir(parents=True)
    (config.RUNS / run / "live-i").touch()
    limits = [{"dist": "dk", "qty": 10, "max_price": 2.0}]
    book, record, lock, posts = [], {}, threading.Lock(), []

    def call(inp, method, url, *, line, name, **kw):
        with lock:
            if method == "POST":
                time.sleep(0.05)
                posts.append(name)
                body = kw["json"]
                keep = {k: body[k] for k in ("customer_ref", "line", "dist", "mpn", "qty", "unit_price")}
                book.append({**keep, "status": "accepted", "order_id": 1, "backorder": 0, "charged_unit_price": 1.0})
                return httpx.Response(200, json=book[0])
            return httpx.Response(200, json={"orders": list(book)})

    def begin(po, line, dist, ref, qty, price):
        record.setdefault("row", {"status": "sent", "order_id": None, "customer_ref": ref, "qty": qty})

    def complete(po, line, dist, ref, res, qty, price, how):
        record["row"] = {"status": "accepted", "order_id": res["order_id"], "customer_ref": ref, "qty": qty}

    receipt = {"line": 7, "unit_price": 1.0, "qty": 10, "ppv": 0, "limits": limits, "expires": time.time() + 99}
    fakes = {
        "order_get": lambda *a: record.get("row"),
        "receipt": lambda *a: receipt,
        "budget": lambda *a: {"approved": 1e9, "spent": 0},
        "order_begin": begin,
        "order_complete": complete,
        "save_decision": lambda *a: None,
        "link_order_decision": lambda *a: None,
    }
    for name, fake in fakes.items():
        monkeypatch.setattr(graph, name, fake)
    monkeypatch.setattr(supplier, "call", call)
    monkeypatch.setattr(config, "LATE_LANDING_RECHECKS", 0)
    rules.note(rules.db_for(run), "approve", rules.target(), "approved", run, "i")
    inp = {"run": run, "instance": "i", "po": "PO", "line": 7, "qty": 10, "price": 1.0, "check": True, "guard": True}
    out, start = [], threading.Barrier(4)

    def worker():
        start.wait()
        out.append(activities_order.place_order(None, inp))

    workers = [threading.Thread(target=worker) for _ in range(4)]
    for t in workers:
        t.start()
    for t in workers:
        t.join()
    assert len(posts) == 1 and sorted(o["how"] for o in out) == ["already_recorded"] * 3 + ["sent"]


DROPPED = httpx.RemoteProtocolError("Server disconnected without sending a response.")


@pytest.mark.parametrize("broken", [DROPPED, httpx.ReadError("reset"), 500, 502, 504])
def test_an_order_whose_connection_or_server_broke_may_have_landed_so_it_is_not_sent_again(world, broken):
    with pytest.raises(httpx.TimeoutException):
        world(broken, 200, retry_timeouts=False)
    assert not world.clock.waits
    status = next(f["status"] for kind, f in world.kept if kind == "tool")
    assert activities_order.may_have_landed(status)


def test_a_read_whose_connection_broke_is_tried_again(world):
    assert world(DROPPED, httpx.ReadError("reset"), 200).status_code == 200


def test_a_supplier_that_cannot_be_reached_took_nothing_so_also_an_order_waits_and_goes_out(world):
    refused = httpx.ConnectError("refused")
    assert world(refused, refused, 200, retry_timeouts=False).status_code == 200
    assert [f["status"] for kind, f in world.kept if kind == "tool"] == ["unreachable", "unreachable", "200"]
    assert not activities_order.may_have_landed("unreachable") and not activities_order.may_have_landed("503")


def test_a_supplier_that_stays_away_counts_as_one_failed_call(world, monkeypatch):
    counted = []
    monkeypatch.setattr(safety, "supplier_call", lambda ok, *a: counted.append(ok))
    with pytest.raises(httpx.ConnectError):
        world(*[httpx.ConnectError("refused")] * 60, guard=True, retry_timeouts=False)
    assert counted == [False]


def test_time_held_by_stop_is_not_taken_from_the_calls_own_time(world):
    held = iter([0, 5000, 0])  # Stop is pressed while the second try waits

    def before_try():
        world.clock.now += next(held)

    assert world(503, 503, 200, before_try=before_try, retry_timeouts=False).status_code == 200
    assert world.clock.now > 5000 and world.clock.waits == [1.0, 2.0]


def test_a_try_after_a_long_stop_gets_the_clients_whole_timeout(monkeypatch, world):
    asked = []

    class Http:
        def request(self, method, url, **kw):
            asked.append(kw.get("timeout"))
            return httpx.Response(503 if len(asked) == 1 else 200, request=httpx.Request(method, "http://s" + url))

    def before_try():
        world.clock.now += config.SUPPLIER_CALL_LIMIT_S - 1

    monkeypatch.setattr(supplier, "http", Http)
    supplier.call({"world": "w"}, "POST", "/x", line=1, name="n", before_try=before_try, retry_timeouts=False)
    assert asked == [None, None]


def test_the_runs_own_time_still_ends_a_held_call(monkeypatch, world):
    monkeypatch.setattr(run_clock, "clamp", lambda run, seconds: min(seconds, 100 - world.clock.now))
    with pytest.raises(httpx.HTTPStatusError):
        world(*[503] * 9, before_try=lambda: setattr(world.clock, "now", world.clock.now + 60))
    assert world.clock.now < 200


def test_a_write_is_not_repeated_with_too_little_time_to_hear_its_answer(world):
    """A send cut short may land all the same; the call ends with the refusal, which is certain."""

    def slow_refusals():
        for _ in range(9):
            world.clock.now += config.SUPPLIER_CALL_LIMIT_S - config.CLIENT_TIMEOUT_S / 2
            yield 503

    with pytest.raises(httpx.HTTPStatusError):
        world(*[], retry_timeouts=False, steps=slow_refusals())
    assert not world.clock.waits


@pytest.mark.parametrize("held", [False, True])
def test_a_write_with_too_little_time_for_its_answer_is_not_sent_and_says_so(world, monkeypatch, held):
    """At the first try, and after Stop held it: the run ends before the supplier could have answered."""
    end = config.CLIENT_TIMEOUT_S / 2 + (100 if held else 0)
    monkeypatch.setattr(run_clock, "clamp", lambda run, seconds: min(seconds, end - world.clock.now))

    def before_try():
        world.clock.now += 100

    with pytest.raises(supplier.NotSent, match="not sent"):
        world(200, retry_timeouts=False, before_try=before_try if held else None)
    assert [f["status"] for kind, f in world.kept if kind == "tool"] == ["not_sent"]
    assert not activities_order.may_have_landed("not_sent")


def test_a_read_still_goes_out_with_the_little_time_that_is_left(world, monkeypatch):
    monkeypatch.setattr(run_clock, "clamp", lambda run, seconds: 1.0)
    assert world(200).status_code == 200
