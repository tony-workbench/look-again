"""The kill switch, the breakers, the hash chain and the replay check (approvals: test_rules.py).
No running services needed."""

import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from lookagain import graph, replay, safety, target, trace, web, web_guard, web_state

RC = {
    "line": 7,
    "unit_price": 10.0,
    "qty": 500,
    "ppv": 0.05,
    "packaging": "carton",
    "moq": 1,
    "limits": json.dumps([{"dist": "dk", "qty": 500, "max_price": 10.5}]),
    "expires": time.time() + 3600,
}


@pytest.fixture(autouse=True)
def clean():
    safety.resume()
    safety._sends.clear()
    safety._errors["n"] = 0
    yield
    safety.resume()


def resume_soon(after=0.3):
    threading.Timer(after, safety.resume).start()


def test_spending_past_the_approval_trips_the_switch_and_holds_the_order():
    t = time.time()
    resume_soon(0.4)
    over = safety.before_order("s2", "i", 7, 500, 10.0, {"spent": 1000.0, "approved": 5000.0})
    assert time.time() - t >= 0.35  # held until Resume
    assert safety.reports("s2")[-1]["breaker"] == "spend"
    assert over and "approved" in over  # and after the Resume the order is refused, never sent
    assert safety.before_order("s2", "i", 7, 100, 10.0, {"spent": 1000.0, "approved": 5000.0}) is None


def test_too_many_orders_a_minute_trips_the_switch(monkeypatch):
    monkeypatch.setattr(safety, "MAX_ORDERS_PER_MINUTE", 3)
    for _ in range(3):
        safety.sent("s3")
    resume_soon()
    safety.before_order("s3", "i", 7, 1, 10.0, {"spent": 0, "approved": 1e9})
    assert safety.reports("s3")[-1]["breaker"] == "order_rate"


def test_supplier_calls_failing_in_a_row_trip_the_switch():
    safety.supplier_call(False, "s4", "i", "submit_order", 7)
    safety.supplier_call(True, "s4", "i", "submit_order", 7)  # a success resets the count
    for _ in range(3):
        safety.supplier_call(False, "s4", "i", "submit_order", 7)
    assert safety.state()["source"] == "breaker:supplier_errors"


def test_the_token_budget_holds_the_next_model_call(monkeypatch):
    monkeypatch.setattr(safety, "MAX_TOKENS_PER_RUN", 100)
    trace.emit("s5", "i", "model", "match_lines", input_tokens=80, output_tokens=30)
    resume_soon()
    safety.before_model("s5", "i", "ask_card")
    assert safety.reports("s5")[-1]["breaker"] == "tokens"


def test_stop_by_hand_holds_until_resume():
    safety.STOP.write_text("")  # touch runs/STOP
    assert safety.state()["source"] == "file"
    t = time.time()
    resume_soon(0.3)
    safety.wait_while_stopped("s6", "i", "order", 7)
    assert time.time() - t >= 0.25
    assert [x["name"] for x in trace.read("s6")] == ["held", "released"]


def test_the_stop_and_resume_buttons():
    c = TestClient(web.app)
    assert c.post("/api/stop", json={"source": "test"}).json()["source"] == "test"
    assert c.get("/api/safety").json()["stopped"] is True
    assert c.post("/api/resume", json={}).json() == {"resumed": True}
    assert c.get("/api/safety").json()["stopped"] is False


def _write(run, recs):
    for r in recs:
        trace.emit(run, "i", **r)


def test_the_hash_chain_finds_an_edit_a_removal_and_survives_a_cut_line():
    run = "chain1"
    for n in range(5):
        trace.emit(run, "i", "step", "x", line=n)
    assert replay.chain(run)["problems"] == []
    p = trace.path(run)
    good = p.read_text().splitlines()
    p.write_text("\n".join(good[:2] + good[3:]) + "\n")  # a line removed
    assert replay.chain(run)["problems"]
    p.write_text("\n".join(good).replace('"line": 4', '"line": 40') + "\n")  # a line edited
    assert any("edited" in x for x in replay.chain(run)["problems"])
    p.write_text("\n".join(good) + "\n" + good[-1][:30] + "\n")  # killed while writing
    trace._last.clear()
    trace.emit(run, "i", "step", "after_restart")  # a new boot continues from the last whole record
    c = replay.chain(run)
    assert c["problems"] == [] and len(c["cut_by_kill"]) == 1


def test_replay_decides_again_and_finds_what_should_not_have_happened():
    run = "replay1"
    rc = {k: RC[k] for k in ("line", "unit_price", "qty", "ppv", "packaging", "moq", "limits", "expires")}
    offer = {"dist": "dk", "unit_price": 10.0, "stock": 100, "packaging": "carton", "moq": 1, "status": "ACTIVE"}
    trace.emit(run, "i", "relate", "save_receipts", version=1, receipts=[rc])
    trace.emit(run, "i", "step", "read_offer:pre_order", line=7, offer=offer)  # stock 100 < 500: must ask
    trace.emit(run, "i", "step", "submit_order", line=7, dist="dk", qty=600, unit_price=10.0, order_id=1)
    trace.emit(run, "i", "step", "submit_order", line=7, dist="dk", qty=600, unit_price=10.0, order_id=2)
    r = replay.check(run)
    assert not r["ok"]
    assert r["decisions_wrong"] and "not asked" in r["decisions_wrong"][0]
    assert len(r["orders_not_covered"]) == 2 and len(r["sent_twice"]) == 1


def test_a_resend_after_a_lookup_that_found_nothing_is_not_twice():
    run = "replay2"
    rc = {k: RC[k] for k in ("line", "unit_price", "qty", "ppv", "packaging", "moq", "limits", "expires")}
    offer = {"dist": "dk", "unit_price": 10.0, "stock": 900, "packaging": "carton", "moq": 1, "status": "ACTIVE"}
    trace.emit(run, "i", "relate", "save_receipts", version=1, receipts=[rc])
    trace.emit(run, "i", "step", "read_offer:pre_order", line=7, offer=offer)
    trace.emit(run, "i", "step", "submit_order", line=7, dist="dk", qty=500, unit_price=10.0, order_id=1)
    trace.emit(run, "i", "step", "lookup_order", line=7, dist="dk", found=0)
    trace.emit(run, "i", "step", "submit_order", line=7, dist="dk", qty=500, unit_price=10.0, order_id=2)
    r = replay.check(run)
    assert r["ok"] and r["decisions_checked"] == 1 and r["sent_twice"] == []


def test_the_console_answers_a_phone_only_with_the_key_and_no_other_site():
    phone = TestClient(web.app, client=("192.168.1.23", 50000))
    assert phone.get("/api/safety").status_code == 401
    assert phone.get("/api/safety", params={"k": web.INBOX_KEYS["manager"]}).status_code == 200
    assert phone.get("/api/safety", headers={"x-inbox-key": web.INBOX_KEYS["manager"]}).status_code == 200
    assert phone.get("/inbox").status_code == 200  # the page itself carries no data
    keyed = {"x-inbox-key": web.INBOX_KEYS["manager"]}  # the key opens the inbox, not the rest of the console
    assert phone.get("/api/scoreboard", headers=keyed).status_code == 403
    assert phone.post("/api/live", json={}, headers=keyed).status_code == 403
    assert phone.post("/api/live/plug", json={}, headers=keyed).status_code == 403
    assert web_guard.PHONE_PATHS.fullmatch("/api/asks/a1/answer") and not web_guard.PHONE_PATHS.fullmatch(
        "/api/asks/history/s0-plain"
    )
    here = TestClient(web.app)
    assert here.get("/api/safety", headers={"host": "attacker.example"}).status_code == 403  # DNS rebinding
    assert (
        here.post("/api/resume", content="{}", headers={"content-type": "text/plain"}).status_code == 403
    )  # another site's form
    assert len(web.INBOX_KEYS["manager"]) >= 16


def test_the_console_takes_small_bodies_and_stays_out_of_frames():
    here = TestClient(web.app)
    big = "{" + " " * web_guard.MAX_BODY + "}"
    assert here.post("/api/resume", content=big, headers={"content-type": "application/json"}).status_code == 413
    unsized = here.post("/api/resume", content=iter([b"{}"]), headers={"content-type": "application/json"})
    assert unsized.status_code == 413  # no length given
    odd = here.post("/api/resume", content="{}", headers={"content-type": "application/json", "content-length": "abc"})
    assert odd.status_code == 413  # a length that is not a number
    assert here.get("/api/safety").headers["cache-control"] == "no-store"  # live state is never shown from a cache
    page = here.get("/inbox")
    assert (
        "frame-ancestors 'none'" in page.headers["content-security-policy"]
        and page.headers["referrer-policy"] == "no-referrer"
    )
    assert here.get("/docs").status_code == 404


def test_a_live_run_is_refused_before_it_starts_when_its_options_are_wrong():
    here = TestClient(web.app)
    assert here.post("/api/live", json={"mode": "everything"}).status_code == 422
    for delay in ("soon", -1, 1e9, True):
        assert here.post("/api/live", json={"manager_delay": delay}).status_code == 422
    assert web_state.LIVE["thread"] is None and here.get("/api/brief/..").status_code == 404


def test_a_refused_signature_ends_the_run_with_nothing_ordered():
    from types import SimpleNamespace

    from lookagain import workflow_run

    seen = []
    ctx = SimpleNamespace(
        instance_id="i",
        call_activity=lambda activity, input: seen.append(input) or "task",
        set_custom_status=seen.append,
    )
    run = workflow_run._not_approved(ctx, {"run": "r"}, "look_again", [{"line": 1}], 10.0, "po_approval", declined=True)
    next(run)
    with pytest.raises(StopIteration) as end:
        run.send({"boot": "b"})
    out = end.value.value
    assert out["results"] == {} and out["expired"] == "po_approval" and out["declined"] is True
    assert seen[0]["summary"] == {"expired": "po_approval", "declined": True}
    signed = [workflow_run.signed_by(x) for x in ({"approve": True}, {"approve": False}, None)]
    assert signed == [True, False, False]


def test_an_answer_must_be_one_the_card_offers(monkeypatch):
    sent = []
    asks = {
        "a1": {"event": "decision", "card": {"options_full": [{"id": "split"}, {"id": "skip"}]}},
        "a2": {"event": "po_reapproval", "card": {}},
    }
    monkeypatch.setattr(graph, "ask_open", lambda i: {"id": i, "instance": "i", **asks[i]})
    monkeypatch.setattr(graph, "ask_answer", lambda *a: None)

    class C:
        def raise_workflow_event(self, inst, ev, data):
            sent.append(data)

        def close(self):
            pass

    monkeypatch.setattr(target, "client", lambda: C())
    c = TestClient(web.app)
    assert c.post("/api/asks/a1/answer", json={"option": "buy-everything"}).status_code == 400
    # an order in the request is refused, not left out quietly
    assert c.post("/api/asks/a1/answer", json={"option": "skip", "orders": [{"qty": 9}]}).status_code == 422
    decisions = {"5": {"orders": [{"dist": "x", "qty": 1e6}]}}
    assert c.post("/api/asks/a2/answer", json={"approve": True, "decisions": decisions}).status_code == 422
    assert not sent
    assert c.post("/api/asks/a1/answer", json={"option": "skip"}).status_code == 200
    assert c.post("/api/asks/a2/answer", json={"approve": True}).status_code == 200
    assert [{k: v for k, v in x.items() if k != "request"} for x in sent] == [
        {"option": "skip", "by": "purchasing manager"},
        {"approve": True, "decisions": {}, "by": "purchasing manager"},
    ]  # orders only ever come from code; who answered comes from the question


def test_a_line_cut_by_a_kill_never_swallows_the_next_record():
    run = "cut2"
    trace.emit(run, "i", "step", "a")
    p = trace.path(run)
    with open(p, "a") as f:
        f.write('{"ts": 1, "half')  # killed mid-write: no line end
    trace._last.clear()
    trace.emit(run, "i", "step", "after_restart")
    c = replay.chain(run)
    assert c["problems"] == [] and c["records"] == 2 and len(c["cut_by_kill"]) == 1


def test_a_trace_cut_off_at_the_end_is_found():
    run = "cut3"
    for n in range(4):
        trace.emit(run, "i", "step", "x", line=n)
    (trace.path(run).parent / "result.json").write_text(
        json.dumps({"replay_check": replay.chain(run) | {"last_hash": replay.chain(run)["last_hash"]}})
    )
    assert replay.chain(run)["problems"] == []
    good = trace.path(run).read_text().splitlines()
    trace.path(run).write_text("\n".join(good[:-1]) + "\n")  # last record removed
    assert any("different record" in x for x in replay.chain(run)["problems"])
    trace.path(run).write_text("\n".join(good[:-1]) + "\n" + good[-1][:20])  # last record made unreadable
    assert replay.chain(run)["problems"]


def test_the_ack_check_stays_fast_on_a_note_full_of_numbers(monkeypatch):
    from lookagain import model

    seen = {}
    monkeypatch.setattr(model, "complete", lambda task, prompt, fb, valid: seen.update(valid=valid) or (fb, {}))
    model.read_ack(" ".join(f"P{i} USD {i * 1.37:.2f}" for i in range(1, 300)), 500, 1)
    t = time.process_time()  # CPU time: a busy machine does not fail it
    seen["valid"]({"unit_price": 123456.7})
    assert time.process_time() - t < 2


def test_the_phone_inbox_shows_late_parts_and_signatures_with_who_they_are_for(monkeypatch):
    monkeypatch.setitem(web_state.LIVE, "run", "r1")
    monkeypatch.setattr(graph, "ask_shown", lambda i: 1_790_000_000.0)
    monkeypatch.setattr(
        graph,
        "asks_open",
        lambda po=None: [
            {
                "id": "a1",
                "event": "replan",
                "instance": "i",
                "lines": [2],
                "level": "manager",
                "card": {
                    "title": "Fork late",
                    "delivery": {"eta_week": 4.0, "start_week": 3},
                    "options_full": [
                        {"id": "expedite", "text": "Pay", "extra_usd": 2280.0},
                        {"id": "start_later", "text": "Later"},
                    ],
                },
            },
            {
                "id": "a2",
                "event": "po_approval",
                "instance": "i",
                "lines": [1],
                "level": "deputy purchasing manager",
                "card": {"total": 393650.0, "package": "abc", "package_summary": {"lines": 161, "compared_lines": 12}},
            },
            {
                "id": "a3",
                "event": "director_line",
                "instance": "i",
                "lines": [2],
                "level": "director",
                "card": {"line": 2, "choice": "Pay", "extra_usd": 2280.0},
            },
        ],
    )
    c = TestClient(web.app)
    got = c.get("/api/inbox", headers={"x-inbox-key": web.INBOX_KEYS["manager"]}).json()["asks"]
    assert [a["kind"] for a in got] == ["late", "sign", "sign"]
    assert got[0]["delivery"]["eta_week"] == 4.0 and [o["id"] for o in got[0]["options"]] == ["expedite", "start_later"]
    assert got[1]["escalated"] is True and got[1]["for"] == "deputy purchasing manager" and got[1]["package"] == "abc"
    assert got[2]["for"] == "operations director" and got[2]["escalated"] is False


def test_stop_and_resume_records_land_in_the_runs_own_trace():
    """Nasiko's copy is checked trace by trace: a Stop written outside the run's trace was missing there."""
    from lookagain import safety, trace

    assert safety._owner(["r-1-L131", "r-1"]) == "r-1"
    assert safety._owner(["r-1-ctb-R002"]) == "r-1"
    assert safety._owner([]) == "-"
    assert trace.trace_id(safety._owner(["r-1-ctb"])) == trace.trace_id("r-1")


def test_writes_refused_for_quota_are_kept_in_dapr_formats(tmp_path, monkeypatch):
    """Catalyst's monthly quota ran out: a Stop and the supplier's confirmations are kept locally,
    as a Dapr state item and as CloudEvents, to be written once the plan allows."""
    import json

    from lookagain import outbox

    monkeypatch.setattr(outbox, "DIR", tmp_path)
    assert outbox.refused_for_quota(RuntimeError("StatusCode.RESOURCE_EXHAUSTED: Monthly request quota exceeded"))
    assert not outbox.refused_for_quota(RuntimeError("connection reset"))
    outbox.state("kvstore", "look-again-stop", json.dumps({"source": "test"}))
    outbox.state("kvstore", "look-again-stop", None)
    outbox.publish("pubsub", "acks", json.dumps({"po": "p", "seq": 0}))
    st = [json.loads(x) for x in (tmp_path / "state.jsonl").read_text().splitlines()]
    assert st[0]["key"] == "look-again-stop" and "value" in st[0] and st[1]["delete"] is True
    ev = json.loads((tmp_path / "publish.jsonl").read_text())
    assert ev["specversion"] == "1.0" and ev["topic"] == "acks" and ev["data"] == {"po": "p", "seq": 0}


def test_stop_reaches_the_delivery_tracker_and_its_late_parts():
    """The tracker (-ctb) and each late part (-ctb-R<n>) pay to expedite: Stop must pause them too."""
    from lookagain.safety import run_of

    assert run_of("s0-look_again-231135-ctb") == "s0-look_again"
    assert run_of("s0-look_again-231135-ctb-R002") == "s0-look_again"
    assert run_of("rec-r1-37-050655-L131") == "rec-r1-37"


def test_resume_pressed_here_holds_here_when_the_shared_store_refuses(monkeypatch, tmp_path):
    """Catalyst refused the write (quota): Resume pressed here must still turn the switch off here."""
    from lookagain import safety

    monkeypatch.setattr(safety, "STOP", tmp_path / "STOP")
    monkeypatch.setattr(safety, "_kv_write", lambda s: False)
    monkeypatch.setattr(safety, "_watch", lambda: None)
    safety._kv["state"] = {"source": "test", "at": 1.0}
    safety.resume()
    assert safety.state() is None


def test_the_upload_never_writes_back_the_live_stop_switch(tmp_path, monkeypatch):
    import json
    import sys

    sys.path.insert(0, "scripts")
    import catalyst_archive as ca

    monkeypatch.setattr(ca, "OUTBOX", tmp_path)
    (tmp_path / "state.jsonl").write_text(
        json.dumps({"store": "kvstore", "key": "look-again-stop", "value": json.dumps({"source": "x"})}) + "\n"
    )
    sent = []
    monkeypatch.setattr(ca.httpx, "post", lambda *a, **k: sent.append(a) or ca.httpx.Response(204))
    monkeypatch.setattr(ca.httpx, "delete", lambda *a, **k: sent.append(a) or ca.httpx.Response(204))
    ca.send_outbox(ca.Store("http://x", {}))
    assert sent == [] and not (tmp_path / "state.jsonl").exists()


def test_an_earlier_attempts_instance_is_marked_in_this_runs_trace(monkeypatch, tmp_path):
    """A worker replaying an instance left open by an earlier attempt: its records are kept and marked stale."""
    from lookagain import config, trace

    monkeypatch.setattr(config, "RUNS", tmp_path)
    monkeypatch.setattr(trace, "path", lambda run: tmp_path / run / "trace.jsonl")
    (tmp_path / "r").mkdir()
    (tmp_path / "r" / "live-r-120246").write_text("started by this attempt")
    trace.emit("r", "r-115815", "kept", "read_offer")  # the earlier attempt's instance
    trace.emit("r", "r-115815-ctb", "kept", "delivery_status")
    trace.emit("r", "r-120246-L131", "kept", "ask_card")  # a child of this attempt
    trace.emit("r", "-", "safety", "stop")
    rows = [json.loads(x) for x in (tmp_path / "r" / "trace.jsonl").read_text().splitlines()]
    assert [(r["instance"], r.get("stale", False)) for r in rows] == [
        ("r-115815", True),
        ("r-115815-ctb", True),
        ("r-120246-L131", False),
        ("-", False),
    ]


def test_run_of_knows_a_run_started_again():
    from lookagain import safety

    assert safety.run_of("s0-look_again-121058-again") == "s0-look_again"
    assert safety.run_of("s0-look_again-121058-again-ctb-R2") == "s0-look_again"


def test_a_write_cut_halfway_leaves_the_old_file(monkeypatch, tmp_path):
    f = tmp_path / "paused.json"
    safety.write_whole(f, "one")

    def cut(self, text):
        raise OSError("disk full")

    monkeypatch.setattr(type(f), "write_text", cut)
    with pytest.raises(OSError):
        safety.write_whole(f, "two")
    assert f.read_text() == "one"


def test_a_model_without_its_key_stops_the_run_before_it_starts(monkeypatch):
    from lookagain import harness

    for k in ("GEMINI_API_KEY", "FAL_KEY", "FAL_KEY_B64", "LA_MODEL_VIA"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(harness, "_model_ok", [])
    monkeypatch.setenv("LA_MODEL", "gemini-4-hydrogen")
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        harness.model_reachable()
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("LA_MODEL", "claude-sonnet")
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        harness.model_reachable()
    monkeypatch.setenv("LA_MODEL", "stand-in")
    harness.model_reachable()


def test_every_setting_is_declared_once_and_documented():
    import re
    from pathlib import Path

    from lookagain.settings import SETTINGS

    root = Path(__file__).resolve().parents[1]
    readers = [
        str(p.relative_to(root))
        for d in ("lookagain", "scripts")
        for p in (root / d).rglob("*.py")
        if re.search(r"os\.(environ|getenv)", p.read_text())
    ]
    assert readers == ["lookagain/settings.py"]  # everything else goes through it
    doc = (root / "docs/run-it.md").read_text()
    example = {line.split("=")[0] for line in (root / ".env.example").read_text().splitlines() if "=" in line}
    public = set(SETTINGS) - {"LA_BOOT"}  # set by the code itself
    assert not {v for v in public if f"`{v}`" not in doc}
    assert example == public


@pytest.mark.parametrize(
    "name, value, word",
    [
        ("LA_WEB_PORT", "eighty", "whole number"),
        ("LA_TIME_SCALE", "0", "at least"),
        ("LA_MODEL_VIA", "pigeon", "one of"),
    ],
)
def test_a_bad_setting_stops_with_its_name(monkeypatch, name, value, word):
    from lookagain import settings

    monkeypatch.setenv(name, value)
    with pytest.raises(settings.SettingError, match=f"{name}.*{word}"):
        settings.check_all()


def test_an_empty_setting_is_the_default(monkeypatch):
    from lookagain import settings

    monkeypatch.setenv("LA_WEB_PORT", "")
    assert settings.whole("LA_WEB_PORT") == 8700
