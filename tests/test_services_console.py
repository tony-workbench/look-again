"""The console: the live run page, the phone inbox, the two keys and what is refused. The supplier, Relate and
the workflow engine are stood in for here; no running services needed."""

import json
from types import SimpleNamespace

import grpc
import httpx
import pytest
from conftest import SHIPPED
from fastapi.testclient import TestClient
from neo4j.exceptions import AuthError, ServiceUnavailable

from lookagain import config, graph, harness, safety, target, trace, web, web_inbox, web_live, web_state
from lookagain.schemas import LiveIn

PHONE = ("192.168.1.23", 50000)
MANAGER, DIRECTOR = web.INBOX_KEYS["manager"], web.INBOX_KEYS["director"]


@pytest.fixture(autouse=True)
def no_run_followed(monkeypatch):
    live_state(monkeypatch, {"run": None, "thread": None, "h": {}, "error": None})
    web_inbox._answered.clear()
    web_inbox._not_kept.clear()
    (config.RUNS / "console.json").unlink(missing_ok=True)
    (config.RUNS / "console-refused.jsonl").unlink(missing_ok=True)
    yield
    (config.RUNS / "console.json").unlink(missing_ok=True)


def live_state(monkeypatch, state):
    state = {"run": None, "thread": None, "h": {}, "error": None} | state
    monkeypatch.setattr(web_state, "LIVE", state)
    monkeypatch.setattr(web_live, "LIVE", state)


def refusals():
    p = config.RUNS / "console-refused.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def signature(event="director_approval", level="director", **card):
    return {"id": f"i:{event}", "instance": "r-120000", "event": event, "lines": [1], "level": level, "card": card}


def _find(asks, ask_id):
    return next((a for a in asks if a["id"] == ask_id), None)


@pytest.fixture
def engine(monkeypatch):
    """Stands in for the workflow engine and the graph's record of answers."""
    got = SimpleNamespace(events=[], answers=[], asks=[])
    client = SimpleNamespace(
        raise_workflow_event=lambda inst, ev, data: got.events.append((inst, ev, data)), close=lambda: None
    )
    monkeypatch.setattr(target, "client", lambda: client)
    monkeypatch.setattr(graph, "asks_open", lambda po=None: list(got.asks))
    monkeypatch.setattr(graph, "ask_open", lambda i: _find(got.asks, i))
    monkeypatch.setattr(graph, "ask_shown", lambda i: _find(got.asks, i).setdefault("shown", 1_790_000_000.0))
    monkeypatch.setattr(graph, "ask_answer", lambda i, body, by: got.answers.append((i, body, by)))
    return got


# --- keys, refusals, limits --------------------------------------------------------------------


def test_the_shipped_console_does_not_know_the_test_client():
    assert "testserver" not in SHIPPED["names"] and "testclient" not in SHIPPED["local"]


def test_one_key_cannot_give_both_signatures(engine):
    engine.asks = [signature()]
    phone = TestClient(web.app, client=PHONE)
    url = "/api/asks/i:director_approval/answer"
    no = phone.post(url, json={"approve": True}, headers={"x-inbox-key": MANAGER})
    assert no.status_code == 403 and no.json()["code"] == "WRONG_ROLE" and not engine.events
    seen = phone.get("/api/inbox", headers={"x-inbox-key": MANAGER}).json()
    assert seen["role"] == "manager"
    assert phone.post(url, json={"approve": True}, headers={"x-inbox-key": DIRECTOR}).status_code == 200
    assert engine.events[0][2]["by"] == "operations director"
    assert "director's link" in engine.answers[0][2]


def test_the_deputy_answers_with_the_link_of_the_person_they_stand_in_for(engine):
    engine.asks = [signature("po_approval", "deputy purchasing manager")]
    phone = TestClient(web.app, client=PHONE)
    r = phone.post(
        "/api/asks/i:po_approval/answer", json={"approve": True}, headers={"x-inbox-key": web.INBOX_KEYS["manager"]}
    )
    assert r.status_code == 200 and engine.events[0][2]["by"] == "deputy purchasing manager"


def test_every_refusal_leaves_a_record_without_the_key():
    phone = TestClient(web.app, client=PHONE)
    assert phone.get("/api/inbox", headers={"x-inbox-key": "not-the-key"}).json()["code"] == "INBOX_KEY"
    phone.post("/api/live", json={}, headers={"x-inbox-key": MANAGER})
    rows = refusals()
    assert [(r["event"], r["path"], r["code"]) for r in rows] == [
        ("console_refused", "/api/inbox", "INBOX_KEY"),
        ("console_refused", "/api/live", "NOT_ALLOWED"),
    ]
    assert all(r["time"].endswith("Z") and r["request"] for r in rows)
    text = json.dumps(rows)
    assert "not-the-key" not in text and MANAGER not in text


def test_wrong_keys_stop_and_answers_are_slowed_down():
    phone = TestClient(web.app, client=PHONE)
    codes = [phone.get("/api/inbox", params={"k": "x"}).status_code for _ in range(12)]
    assert codes == [401] * 10 + [429] * 2
    assert phone.get("/api/inbox", params={"k": MANAGER}).status_code == 429  # guessing on is not worth it
    assert TestClient(web.app, client=("192.168.1.24", 1)).get("/api/safety", params={"k": MANAGER}).status_code == 200
    here = TestClient(web.app)
    codes = [here.post("/api/resume", json={}).status_code for _ in range(31)]
    assert codes == [200] * 30 + [429]


def test_the_links_carry_two_keys_and_neither_is_printed(monkeypatch, capsys):
    import uvicorn

    monkeypatch.setattr(web, "HERE_ONLY", False)
    monkeypatch.setattr(web, "lan_ip", lambda: "10.0.0.5")
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: None)
    web.main()
    out = capsys.readouterr()
    assert MANAGER not in out.out + out.err and DIRECTOR not in out.out + out.err
    link = TestClient(web.app).get("/api/inbox/link").json()
    assert MANAGER in link["link"] and DIRECTOR in link["director_link"]


def test_pages_are_asked_for_again_and_state_is_never_cached():
    c = TestClient(web.app)
    assert c.get("/").headers["cache-control"] == "no-cache"
    assert c.get("/static/app.js").headers["cache-control"] == "no-cache"
    assert c.get("/health").json() | {"commit": None} == {"ok": True, "service": "console", "commit": None}


# --- answers -------------------------------------------------------------------------------------


def test_an_answer_can_be_followed_from_the_press_to_the_trace(engine):
    run = "follow"
    (config.RUNS / run).mkdir(exist_ok=True)
    ask = signature("po_approval", "manager", total=10.0) | {"instance": f"{run}-120000", "created": 1_700_000_000.0}
    engine.asks = [ask]
    live = {"run": run}
    c = TestClient(web.app)
    web_state.LIVE.update(live)
    q = c.get("/api/inbox").json()["asks"][0]
    assert q["asked_at"] == "2023-11-14T22:13:20.000Z" and q["answer_by"] > q["asked_at"] and q["can_answer"]
    assert c.get("/api/inbox").json()["asks"][0]["shown_at"] == q["shown_at"]  # when it was first shown
    r = c.post(f"/api/asks/{q['id']}/answer", json={"approve": True, "revision": q["revision"]})
    rid = r.headers["x-request-id"]
    assert engine.events[0][2] == {"approve": True, "by": "purchasing manager", "request": rid}
    rec = trace.read(run)[-1]
    assert (rec["kind"], rec["name"], rec["request"]) == ("console", "answer", rid)
    assert rec["shown_at"] == q["shown_at"] and rec["via"] == "the console's own computer"


def test_an_answer_to_a_card_that_changed_is_refused(engine):
    engine.asks = [signature("po_approval", "manager", total=10.0)]
    c = TestClient(web.app)
    old = c.get("/api/asks").json()[0]["revision"]
    engine.asks = [signature("po_approval", "manager", total=99.0)]
    r = c.post("/api/asks/i:po_approval/answer", json={"approve": True, "revision": old})
    assert r.status_code == 409 and r.json()["code"] == "QUESTION_CHANGED" and not engine.events


def test_an_undelivered_answer_leaves_the_question_open(engine, monkeypatch):
    def down(*a, **k):
        raise grpc.RpcError()

    engine.asks = [signature("po_approval", "manager")]
    monkeypatch.setattr(target, "client", lambda: SimpleNamespace(raise_workflow_event=down, close=lambda: None))
    r = TestClient(web.app).post("/api/asks/i:po_approval/answer", json={"approve": True})
    assert r.status_code == 503 and r.json()["code"] == "ENGINE_OFFLINE" and not engine.answers


def test_an_answer_the_graph_could_not_keep_is_not_sent_to_the_run_twice(engine, monkeypatch):
    engine.asks = [signature("po_approval", "manager")]
    kept, up = [], [False]

    def ask_answer(ask_id, body, by):
        if not up[0]:
            raise ServiceUnavailable("gone for a moment")
        kept.append((ask_id, body["approve"]))

    monkeypatch.setattr(graph, "ask_answer", ask_answer)
    c, url = TestClient(web.app), "/api/asks/i:po_approval/answer"
    assert c.post(url, json={"approve": True}).status_code == 503 and len(engine.events) == 1
    up[0] = True  # the graph is back and still shows the question as open
    r = c.post(url, json={"approve": False})
    assert r.status_code == 409 and r.json()["code"] == "ASK_CLOSED"
    assert len(engine.events) == 1 and kept == [("i:po_approval", True)]


PACKAGE = [
    {"line": 1, "part": "Frame", "qty": 500, "chosen": {"dist": "dk", "unit_price": 41.5}},
    {"line": 2, "part": "Fork", "qty": 1000, "need": 600, "chosen": {"dist": "alt", "unit_price": 3}},
]


def test_a_signature_shows_every_line_of_the_order_it_is_for(engine, monkeypatch):
    asked = []
    monkeypatch.setattr(graph, "package_lines", lambda po, h=None: asked.append((po, h)) or PACKAGE)
    first = signature("po_approval", "manager", total=10.0, package="abc") | {"po": "24117-r"}
    second = signature("director_approval", total=10.0) | {"po": "24117-r"}
    other = signature("decision", "manager") | {"po": "24117-r"}
    engine.asks = [first, second, other]
    phone = TestClient(web.app, client=("10.0.0.9", 1), base_url="http://127.0.0.1:8700")
    got = phone.get("/api/asks/i:po_approval/lines", headers={"x-inbox-key": MANAGER})
    assert got.status_code == 200 and got.json()["lines"] == [
        {"line": 1, "part": "Frame", "supplier": "primary supplier", "qty": 500, "need": 500, "unit_price": 41.5},
        {
            "line": 2,
            "part": "Fork",
            "supplier": "second approved supplier",
            "qty": 1000,
            "need": 600,
            "unit_price": 3.0,
        },
    ]
    assert phone.get("/api/asks/i:director_approval/lines", headers={"x-inbox-key": DIRECTOR}).status_code == 200
    assert asked == [("24117-r", "abc"), ("24117-r", None)]
    assert phone.get("/api/asks/i:po_approval/lines").status_code == 401  # no key, no order
    for closed in ("i:decision", "i:gone"):  # only an open signature on the whole order
        assert phone.get(f"/api/asks/{closed}/lines", headers={"x-inbox-key": MANAGER}).status_code == 404
    monkeypatch.setattr(graph, "package_lines", lambda po, h=None: None)
    r = phone.get("/api/asks/i:po_approval/lines", headers={"x-inbox-key": MANAGER})
    assert r.json()["code"] == "NO_PACKAGE"


def test_a_whole_order_approved_again_lists_the_changed_lines_and_then_the_others(engine, monkeypatch):
    monkeypatch.setattr(graph, "package_lines", lambda po, h=None: pytest.fail("the card has the lines"))
    was, now = {"dist": "dk", "qty": 500, "unit_price": 2}, {"dist": "alt", "qty": 600, "unit_price": 2.5}
    moved = [{"line": 1, "approved": was, "now": [now], "why": ["stock 0, the line needs 500"]}]
    same = [{"line": 2, "dist": "dk", "qty": 1000, "need": 600, "unit_price": 3}]
    old = {"changed": [1], "approved": {"1": was}, "now": {"1": {"dist": "dk", "unit_price": 4, "order_qty": 700}}}
    engine.asks = [
        signature("po_reapproval", "manager", total=10.0, moved=moved, same=same) | {"po": "24117-r"},
        signature("director_reapproval", total=10.0, moved=moved, same=same) | {"po": "24117-r"},
    ]
    phone = TestClient(web.app, client=("10.0.0.9", 1), base_url="http://127.0.0.1:8700")
    for event, key in (("po_reapproval", MANAGER), ("director_reapproval", DIRECTOR)):
        ask = next(a for a in engine.asks if a["event"] == event)
        (line,) = web_inbox.inbox_ask(ask, None).model_dump()["moved"]
        assert line["approved"] == {"supplier": "primary supplier", "qty": 500, "unit_price": 2.0}
        assert line["now"] == [{"supplier": "second approved supplier", "qty": 600, "unit_price": 2.5}]
        assert line["why"] == ["stock 0, the line needs 500"] and line["part"]
        (rest,) = phone.get(f"/api/asks/i:{event}/lines", headers={"x-inbox-key": key}).json()["lines"]
        assert (rest["line"], rest["qty"], rest["need"], rest["unit_price"]) == (2, 1000, 600, 3.0)
        assert web_inbox.inbox_ask(ask, None).unchanged == 1
    (line,) = web_inbox._moved(old)  # a card from before it had the list
    was_asked = web_inbox.inbox_ask(signature("po_reapproval", "manager", **old), None)
    assert was_asked.unchanged is None  # so the page calls the list the order as first approved
    assert (line.approved.unit_price, line.now[0].unit_price, line.now[0].qty) == (2.0, 4.0, 700)


def test_a_signature_needs_a_yes_or_a_no_and_nothing_unknown(engine):
    engine.asks = [signature("po_approval", "manager")]
    c, url = TestClient(web.app), "/api/asks/i:po_approval/answer"
    assert c.post(url, json={}).status_code == 400
    r = c.post(url, json={"approve": True, "decisions": {}})
    assert r.status_code == 422 and r.json()["code"] == "BAD_FIELD" and "decisions" in r.json()["detail"]
    assert c.post(url, json={"approve": "yes"}).status_code == 422 and not engine.events


def test_questions_that_go_to_a_deputy_say_until_when():
    base = {"event": "decision", "level": "manager", "created": 1000.0}
    first = web_inbox.answer_by(base)
    assert first < web_inbox.answer_by({**base, "level": "deputy purchasing manager"})
    assert web_inbox.answer_by({**base, "event": "ack_review_7"}) > first
    assert web_inbox.answer_by({"event": "decision"}) is None


# --- services that are off -------------------------------------------------------------------------


@pytest.fixture
def relate_refuses(monkeypatch):
    def refuse(*a, **k):
        raise AuthError("the login")

    monkeypatch.setattr(graph, "run", refuse)


MODES = ("scratch", "plain", "reapprove", "look_again")


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("crash", [True, False])
@pytest.mark.parametrize("relate_up", [True, False])
def test_every_kind_of_run_opens_through_every_address(mode, crash, relate_up, monkeypatch, request, caplog):
    if relate_up:
        monkeypatch.setattr(graph, "run", lambda *a, **k: [])
    else:
        request.getfixturevalue("relate_refuses")
    run = f"open-{mode}"
    d = config.RUNS / run
    d.mkdir(exist_ok=True)
    (d / "trace.jsonl").unlink(missing_ok=True)
    trace.emit(run, "i", "step", "submit_order", line=1)
    order = {
        "line": 1,
        "dist": "dk",
        "qty": 5,
        "charged_unit_price": 1.0,
        "backorder": 0,
        "lead_weeks": 0,
        "order_id": 1,
    }
    result = {
        "run": run, "mode": mode, "crash": crash, "status": "COMPLETED", "seconds": 1.0, "po": "p", "output": None,
        "events": [{"ts": 1.0, "what": "crash" if crash else "pause"}], "orders": [order], "manager": [],
        "boots": ["b"], "instances": ["i"], "time_scale": 10, "human_scale": 360,
    }  # fmt: skip
    (d / "result.json").write_text(json.dumps(result))
    c = TestClient(web.app, raise_server_exceptions=False)
    for part in ("trace", "board", "asks/history", "repairs"):
        assert c.get(f"/api/{part}/{run}").status_code == 200, part
    assert c.get(f"/api/brief/{run}").status_code == 404  # not on the scoreboard
    for url in (f"/api/audit/{run}", f"/api/why/{run}/131", f"/api/search/{run}?q=tire", "/api/asks"):
        r = c.get(url)
        assert r.status_code == (200 if relate_up else 503), url
        assert relate_up or (r.json()["code"] == "RELATE_OFFLINE" and "stack.sh" in r.json()["detail"])


def test_a_folder_that_is_not_a_whole_run_is_left_out():
    (config.RUNS / "half").mkdir(exist_ok=True)
    (config.RUNS / "half" / "result.json").write_text(json.dumps({"run": "half", "status": "COMPLETED"}))
    c = TestClient(web.app)
    assert "half" not in [r["run"] for r in c.get("/api/runs").json()]
    assert c.get("/api/board/half").json()["code"] == "NOT_A_WHOLE_RUN"


def test_an_unexpected_error_is_logged_by_type_and_answered_with_one_sentence(monkeypatch, capsys):
    monkeypatch.setattr(web_state, "scoreboard", lambda: 1 / 0)
    r = TestClient(web.app, raise_server_exceptions=False).get("/api/scoreboard")
    assert r.status_code == 500 and r.json() == {"detail": "internal server error", "code": "INTERNAL"}
    rows = [json.loads(x) for x in capsys.readouterr().err.splitlines() if x.startswith("{")]
    assert any(x["event"] == "unexpected_error" and x["code"] == "ZeroDivisionError" for x in rows)


def test_live_says_when_the_questions_could_not_be_read(monkeypatch, tmp_path, relate_refuses):
    live_state(monkeypatch, {"run": "r"})
    monkeypatch.setattr(web_live, "supplier_orders", lambda run: [])
    s = web_live.live()
    assert s["questions_available"] is False and s["asked"] == []


# --- the live run ----------------------------------------------------------------------------------


def test_a_restarted_console_finds_the_run_it_followed(monkeypatch, engine):
    (config.RUNS / "live-1").mkdir(exist_ok=True)
    web_state.remember("live-1", "press-0001")
    monkeypatch.setattr(web_live, "supplier_orders", lambda run: [])
    s = web_live.live()
    assert s["run"] == "live-1" and s["restored"] and not s["running"]
    assert TestClient(web.app).get("/api/inbox").json()["run"] == "live-1"


def test_the_same_press_sent_twice_starts_one_run(monkeypatch):
    runs = []
    monkeypatch.setattr(harness, "run_one", lambda mode, run, **k: runs.append(run))
    c = TestClient(web.app)
    a = c.post("/api/live", json={"operation_id": "press-0002"})
    web_state.LIVE["thread"].join(5)
    b = c.post("/api/live", json={"operation_id": "press-0002"})
    assert a.status_code == b.status_code == 202 and a.json() == b.json() and len(runs) == 1


def test_a_second_start_while_a_run_is_going_is_refused(monkeypatch):
    import threading

    live_state(monkeypatch, {"run": "first", "thread": threading.current_thread(), "h": {}, "error": None})
    monkeypatch.setattr(harness, "run_one", lambda *a, **k: pytest.fail("a second run started"))
    r = TestClient(web.app).post("/api/live", json={"operation_id": "press-0003"})
    assert r.status_code == 409 and r.json()["code"] == "RUN_GOING" and web_state.LIVE["run"] == "first"


def test_the_plug_needs_a_live_run():
    assert TestClient(web.app).post("/api/live/plug", json={}).status_code == 409


def test_idle_console_shows_shared_stop(monkeypatch):
    live_state(monkeypatch, {"run": None, "thread": None, "h": {}, "error": None})
    monkeypatch.setattr(safety, "state", lambda: {"source": "another console"})
    assert web_live.live()["stopped"]["source"] == "another console"


def test_stale_plug_cannot_interrupt_a_new_run(monkeypatch):
    import threading

    state = {"run": "new", "thread": threading.current_thread(), "h": {}}
    live_state(monkeypatch, state)
    state = web_state.LIVE
    client = TestClient(web.app)
    assert client.post("/api/live/plug", json={"run": "old", "when": "now"}).status_code == 409
    assert not state["h"]
    assert client.post("/api/live/plug", json={"run": "new", "when": "now"}).status_code == 200
    assert state["h"]["kill_now"]


def test_the_live_demo_can_schedule_the_recorded_break(monkeypatch):
    calls = []

    class InlineThread:
        def __init__(self, target, daemon):
            self.target = target

        def start(self):
            self.target()

        def is_alive(self):
            return False

    live_state(monkeypatch, {"run": None, "thread": None})
    monkeypatch.setattr(web_live.threading, "Thread", InlineThread)
    monkeypatch.setattr(harness, "run_one", lambda mode, run, **kwargs: calls.append((mode, kwargs)))
    # Invoke the route directly because Starlette itself uses threads.
    monkeypatch.setattr(web_live.time, "strftime", lambda *args: "130000")
    first = web_live.start(LiveIn(break_at_123=True))
    second = web_live.start(LiveIn(phone=True))
    assert first.run != second.run
    assert [call[0] for call in calls] == ["look_again", "look_again"]
    assert calls[0][1]["kills"] == ["after_send:123"]
    assert calls[1][1]["kills"] is None and calls[1][1]["phone"]


def test_the_phone_shows_the_did_it_arrive_card_and_takes_only_its_two_answers(monkeypatch):
    """The card for an order that may or may not have reached the supplier is a card like any other:
    listed in the phone inbox, answered with one of the options code wrote."""
    card = {
        "title": "Did the supplier get the order for line 123?",
        "note": "ask the supplier",
        "order": {"qty": 500, "unit_price": 18.0, "dist": "dk"},
        "options_full": [
            {"id": "found", "text": "has it", "extra_usd": 0.0},
            {"id": "resend", "text": "send again", "extra_usd": 0.0},
        ],
    }
    ask = {
        "id": "inst-U123:unknown_123_dk_0",
        "instance": "inst-U123",
        "event": "unknown_123_dk_0",
        "lines": [123],
        "level": "manager",
        "card": card,
    }
    raised, answered = [], []
    monkeypatch.setattr(graph, "asks_open", lambda po=None: [ask])
    monkeypatch.setattr(graph, "ask_open", lambda i: _find([ask], i))
    monkeypatch.setattr(graph, "ask_shown", lambda i: 1_790_000_000.0)
    monkeypatch.setattr(graph, "ask_answer", lambda i, body, by: answered.append(body))
    monkeypatch.setattr(
        target,
        "client",
        lambda: SimpleNamespace(
            raise_workflow_event=lambda inst, ev, data: raised.append((inst, ev, data)), close=lambda: None
        ),
    )
    web_state.LIVE["run"] = "r"
    c = TestClient(web.app)
    got = c.get("/api/inbox", params={"k": MANAGER}).json()["asks"]
    assert got[0]["kind"] == "unknown" and [o["id"] for o in got[0]["options"]] == ["found", "resend"]
    url = f"/api/asks/{ask['id']}/answer"
    assert c.post(url, json={"option": "ship_it"}, params={"k": MANAGER}).status_code == 400
    assert c.post(url, json={"option": "resend"}, params={"k": MANAGER}).status_code == 200
    assert raised[0][1] == "unknown_123_dk_0" and raised[0][2]["option"] == "resend"


def test_unavailable_supplier_is_not_an_empty_ledger(monkeypatch):
    live_state(monkeypatch, {"run": "absent", "h": {}, "thread": None, "error": None})
    monkeypatch.setattr(graph, "asks_open", lambda po: [])
    monkeypatch.setattr(
        web_live.httpx,
        "get",
        lambda *a, **k: httpx.Response(503, request=httpx.Request("GET", "http://supplier"), json={"orders": []}),
    )
    state = web_live.live()
    assert not state["supplier_available"]
    assert state["duplicates"] is state["missing_lines"] is None


def test_live_empty_lookup_is_not_a_recovered_order(monkeypatch, tmp_path):
    live_state(monkeypatch, {"run": "lookup", "h": {}, "thread": None, "error": None})
    monkeypatch.setattr(graph, "asks_open", lambda po: [])
    monkeypatch.setattr(config, "RUNS", tmp_path)
    (tmp_path / "lookup").mkdir()
    (tmp_path / "lookup" / "trace.jsonl").touch()
    lookup = dict(ts=1, kind="step", name="lookup_order", line=123, found=0, status="ok")
    monkeypatch.setattr(trace, "read", lambda run: [lookup, dict(ts=2, kind="relate", name="order_complete", line=123)])
    monkeypatch.setattr(
        web_live.httpx,
        "get",
        lambda *a, **k: httpx.Response(200, request=httpx.Request("GET", "http://supplier"), json={"orders": []}),
    )
    state = web_live.live()
    assert state["looked_up"] == [123] and not state["found_orders"]
    assert state["lines"][123] == "ordered" and 123 in state["missing_lines"]
    lookup["found"] = 1
    lookup["order_ids"] = [12]
    assert not web_live.live()["found_orders"]
    orders = [{"line": 123, "order_id": 15, "dist": "dk"}]
    monkeypatch.setattr(
        web_live.httpx,
        "get",
        lambda *a, **k: httpx.Response(200, request=httpx.Request("GET", "http://supplier"), json={"orders": orders}),
    )
    assert not web_live.live()["found_orders"]
    orders[0]["order_id"] = 12
    lookup["found_status"] = ["processing"]
    assert not web_live.live()["found_orders"]
    lookup["found_status"] = ["open"]
    assert web_live.live()["found_orders"] == {123: 12}


def _live_run(monkeypatch, tmp_path, spans, asks=()):
    live_state(monkeypatch, {"run": "r", "h": {}, "thread": None, "error": None})
    monkeypatch.setattr(graph, "asks_open", lambda po: list(asks))
    monkeypatch.setattr(config, "RUNS", tmp_path)
    (tmp_path / "r").mkdir()
    (tmp_path / "r" / "trace.jsonl").touch()
    monkeypatch.setattr(trace, "read", lambda run: [dict(ts=i, **s) for i, s in enumerate(spans)])
    monkeypatch.setattr(
        web_live.httpx,
        "get",
        lambda *a, **k: httpx.Response(200, request=httpx.Request("GET", "http://supplier"), json={"orders": []}),
    )
    return web_live.live()


def test_live_says_which_part_of_the_run_it_is_in(monkeypatch, tmp_path):
    read = dict(kind="step", name="read_offer:approval")
    status = dict(kind="step", name="delivery_status", lines_received=150, bikes_buildable=0, done=False)
    s = _live_run(
        monkeypatch,
        tmp_path,
        [dict(read, line=1), dict(read, line=1), dict(read, line=2), status, dict(status, lines_received=160)],
        [{"id": "a", "event": "replan", "lines": [2]}],
    )
    assert s["offers_read"] == 2 and s["late"] == [2] and not s["asked"] and not s["signing"]
    assert s["deliveries"] == {"lines_received": 160, "bikes_buildable": 0, "done": False}


def test_live_before_anything_was_read(monkeypatch, tmp_path):
    s = _live_run(monkeypatch, tmp_path, [], [{"id": "a", "event": "director_approval", "lines": []}])
    assert s["offers_read"] == 0 and s["deliveries"] is None and s["late"] == [] and s["signing"]


def test_a_live_run_without_the_services_says_what_to_start(monkeypatch):
    def refused(*a, **k):
        raise httpx.ConnectError("[Errno 61] Connection refused")

    live_state(monkeypatch, {"run": None, "thread": None, "h": {}, "error": None})
    monkeypatch.setattr(harness, "run_one", refused)
    web_live.start(LiveIn())
    web_state.LIVE["thread"].join(5)
    assert "scripts/stack.sh" in web_state.LIVE["error"]


def test_a_first_visit_with_nothing_recorded_is_empty_and_the_same_twice(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "RUNS", tmp_path)
    live_state(monkeypatch, {"run": None, "thread": None, "h": {}, "error": None})
    c = TestClient(web.app)
    first, again = (
        {url: c.get(url) for url in ("/", "/inbox", "/api/runs", "/api/inbox", "/api/live", "/api/safety")}
        for _ in "ab"
    )
    assert {r.status_code for r in (*first.values(), *again.values())} == {200}
    assert first["/api/inbox"].json() == again["/api/inbox"].json() and first["/api/inbox"].json()["asks"] == []
    assert first["/api/runs"].json() == again["/api/runs"].json() and first["/"].text == again["/"].text


def test_the_demo_pages_import_map_may_run_and_no_other_inline_script():
    policy = TestClient(web.app).get("/demo/").headers["content-security-policy"]
    script = next(x for x in policy.split("; ") if x.startswith("script-src"))
    page = (config.ROOT / "demo" / "index.html").read_text()
    assert script.startswith("script-src 'self'") and "unsafe" not in script
    assert all(word in page for word in script.split()[2:])
