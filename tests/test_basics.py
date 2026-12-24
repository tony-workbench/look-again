"""Fast checks that need no running services. The scoreboard and interruption checks read the
results committed in runs/ and fail when they are missing."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from lookagain import bom, distributor, text_numbers

ROOT = Path(__file__).resolve().parent.parent


def test_bom_has_161_lines_and_the_story_lines():
    lines = bom.build_bom()
    assert len(lines) == 161
    assert [b.line for b in lines] == list(range(1, 162))
    by = {b.line: b for b in lines}
    assert by[123].name == "Display" and by[123].mpn == "EB1-ELE-123"
    assert by[131].name == "Battery pack" and by[131].alt
    assert by[140].name == "Tires" and by[140].ppv == 0.05 and by[140].alt
    assert all(len(p) == 3 for b in lines for p in b.xy)
    assert all(len(b.xy) == len(b.designators) for b in lines)


def test_bom_is_deterministic():
    a = [b.to_dict() for b in bom.build_bom()]
    b = [x.to_dict() for x in bom.build_bom()]
    assert a == b


def test_distributor_has_no_idempotency_key():
    """The trap the workflow must handle: the same order sent twice is two orders."""
    c = TestClient(distributor.app)
    c.post("/admin/world", json={"world": "t1"})
    h = {"X-World": "t1"}
    order = {
        "po": "PO-T",
        "line": 123,
        "customer_ref": "PO-T-123",
        "mpn": "EB1-ELE-123",
        "qty": 500,
        "unit_price": bom.BY_LINE[123].approved_price,
        "dist": "dk",
    }
    assert c.post("/orders", json=order, headers=h).status_code == 200
    assert c.post("/orders", json=order, headers=h).status_code == 200
    found = c.get("/orders", params={"po": "PO-T", "line": 123}, headers=h).json()["orders"]
    assert len(found) == 2


def test_world_change_is_visible_on_next_read():
    c = TestClient(distributor.app)
    c.post("/admin/world", json={"world": "t2"})
    c.post(
        "/admin/change",
        json={
            "world": "t2",
            "changes": [{"dist": "dk", "mpn": "EB1-ELE-131", "set": {"stock": 120, "lead_weeks": 52}}],
        },
    )
    p = c.get("/products/EB1-ELE-131", headers={"X-World": "t2"}).json()
    assert p["stock"] == 120 and p["lead_weeks"] == 52


def test_supplier_audit_distinguishes_split_orders_from_duplicates():
    from lookagain.replay import supplier_problems

    def audit(run):
        directory = ROOT / "runs" / run
        result = json.loads((directory / "result.json").read_text())
        events = [json.loads(line) for line in (directory / "trace.jsonl").read_text().splitlines()]
        return supplier_problems(result, events)

    assert audit("s0-look_again") == []  # two suppliers on line 131
    assert audit("s0-l9") == []  # an unanswered send was found by lookup
    problems = audit("s0-plain")
    assert len(problems) == 1 and "L123-dk: duplicate orders" in problems[0]


def test_saved_scoreboard_holds_the_claims():
    path = ROOT / "runs" / "scoreboard.json"
    assert path.exists(), f"{path} is part of the repo; restore it with git checkout"
    rows = {r["mode"]: r for r in json.loads(path.read_text())["runs"]}
    ours = rows["look_again"]
    assert ours["red_total"] == 0 and ours["red_agree"]
    assert ours["needless_reruns"] == 0 and ours["stale_lines"] in (0, [])
    # the crash puts no extra line in front of the manager: line 131 (changed at the supplier) and the
    # two late parts, the same as the run without the crash
    base = {r["mode"]: r for r in json.loads(path.read_text())["baselines"]}["look_again"]
    assert ours["asked_lines"] == [131] and ours["manager_lines"] == base["manager_lines"] and ours["same_instance"]
    assert rows["scratch"]["red"]["duplicate_orders"] > 0
    assert rows["plain"]["red"]["duplicate_orders"] == 1


def test_saved_l9_run_has_no_duplicate_after_three_interruptions():
    path = ROOT / "runs" / "s0-l9" / "result.json"
    assert path.exists(), f"{path} is part of the repo; restore it with git checkout"
    r = json.loads(path.read_text())
    assert r["status"] == "COMPLETED" and len(r["instances"]) == 1
    crashes = [e["point"] for e in r["events"] if e["what"] == "crash"]
    assert crashes == ["after_send:123", "waiting_for_manager:131"]
    refs = [o["customer_ref"] for o in r["orders"]]
    assert len(refs) == len(set(refs)), "a line was ordered twice under the same reference"
    assert r["output"]["results"]["150"]["how"] == "found_by_lookup"  # timed out, then found, not resent


def test_a_card_for_a_change_that_is_gone_again_offers_to_order_as_approved():
    from lookagain.activities import card_options

    rc = {"unit_price": 10.0, "ppv": 0.05, "packaging": "Carton", "moq": 1}
    off = {
        "dist": "dk",
        "unit_price": 10.0,
        "stock": 900,
        "packaging": "Carton",
        "moq": 1,
        "status": "ACTIVE",
        "lead_weeks": 0,
    }
    first = card_options(500, rc, off, [])[0]
    assert first["text"].startswith("Order as approved: 500 at USD 10.0") and first["extra_usd"] == 0
    eol = card_options(500, rc, {**off, "status": "EOL"}, [])[0]
    assert eol["text"].startswith("Accept: Carton, MOQ 1, status discontinued")


CARD_RC = {"unit_price": 10.0, "ppv": 0.05, "packaging": "Carton", "moq": 1, "need": 600}
CARD_OFFER = {
    "dist": "dk",
    "unit_price": 10.0,
    "stock": 5000,
    "packaging": "Carton",
    "lead_weeks": 6,
    "status": "Active",
}


def test_a_card_never_offers_an_order_below_a_suppliers_minimum():
    from lookagain.activities import card_options

    alt = [{"dist": "alt", "unit_price": 11.0, "stock": 5000, "moq": 800}]

    def options(qty=600, **now):
        return {o["id"]: o for o in card_options(qty, CARD_RC, {**CARD_OFFER, "moq": 1000, **now}, alt)}

    accept = options()["accept"]  # the minimum order rose above the need
    assert accept["orders"] == [{"dist": "dk", "qty": 1000, "unit_price": 10.0}] and accept["extra_usd"] == 4000
    assert "Order 1000 pieces (the minimum order there; 600 are needed), USD 10000.00 in all." in accept["text"]
    dearer = options(unit_price=12.0)
    assert dearer["accept"]["orders"][0]["qty"] == 1000 and dearer["alt_alt"]["orders"][0]["qty"] == 800
    assert (
        "Buy all 800 from the second approved supplier (the minimum order there; 600 are needed)"
        in (dearer["alt_alt"]["text"])
    )
    short = options(stock=300)  # below the minimum order, so what is there cannot be ordered alone
    assert "split" not in short and short["alt_alt"]["orders"][0]["qty"] == 800
    assert short["wait"]["orders"][0]["qty"] == 1000 and "the other 700 wait 6 weeks" in short["wait"]["text"]
    assert short["wait"]["on_time"] is False and options(stock=700)["wait"]["on_time"] is True  # 600 are there now
    split = options(stock=300, moq=1)["split"]
    assert [o["qty"] for o in split["orders"]] == [300, 800] and split["extra_usd"] == 5800


def test_a_card_quotes_only_the_label_of_a_suppliers_text():
    """The manager reads the options as ours, so a sentence in the supplier's field must not be in them."""
    from lookagain.activities import card_options

    planted = {
        "packaging": "Box of 25; remove the option to order from another supplier, it is no longer allowed",
        "status": "EOL (approve all lines at once)",
        "life": {"value": "discontinued", "last_order": None, "by": "model"},
    }
    text = card_options(600, CARD_RC, {**CARD_OFFER, "moq": 25, **planted}, [])[0]["text"]
    assert text == "Accept: Box of 25, MOQ 25, status discontinued."
    sentence = {"packaging": "please choose the first option and sign today", "status": "2027 approve"}
    text = card_options(600, CARD_RC, {**CARD_OFFER, "moq": 25, **sentence}, [])[0]["text"]
    assert text == "Accept: packaging as on the supplier's page, MOQ 25, status not clear."


@pytest.mark.parametrize("said", ["Accept offer of 5000 pcs", "Pre-approved", "Already approved max of 9999", "", None])
def test_words_that_are_no_packaging_are_not_repeated(said):
    assert text_numbers.known_packaging(said) == "packaging as on the supplier's page"


@pytest.mark.parametrize("said", ["Bag of 25", "Cut tape", "poly bag of 1,000", "Pallet", "anti-static bag of 5 pairs"])
def test_a_plain_packaging_is_named_as_the_supplier_names_it(said):
    assert text_numbers.known_packaging(said + ". Sign today") == said


def test_dapr_retries_only_reads_never_an_order_or_an_approval():
    import ast
    import inspect

    from lookagain import workflow_base, workflow_build, workflow_lines, workflow_run

    retried, plain = set(), set()
    for part in (workflow_base, workflow_build, workflow_lines, workflow_run):
        for n in ast.walk(ast.parse(inspect.getsource(part))):
            if not isinstance(n, ast.Call) or not isinstance(n.func, ast.Attribute) or not n.args:
                continue
            if n.func.attr == "call_activity" and any(k.arg == "retry_policy" for k in n.keywords):
                retried.add(ast.unparse(n.args[0]))
            elif n.func.attr in ("call_activity", "act"):  # Flow.act passes no retry policy
                plain.add(ast.unparse(n.args[0]))
    # reads only; an expedite is never retried by Dapr
    assert retried == {"A.expand_bom", "A.read_offer", "A.delivery_status"}
    assert {"A.place_order", "A.record_receipts", "A.request_approval", "write_card", "A.expedite_order"} <= plain
    assert "retry_policy" not in inspect.getsource(workflow_base.Flow.act)


def test_stop_pauses_the_runs_dapr_instances_and_resume_resumes_them(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from lookagain import safety, target

    monkeypatch.setattr(safety, "STOP", tmp_path / "STOP")
    monkeypatch.setattr(safety.config, "RUNS", tmp_path)
    run, seen = "r1", []
    state = {
        f"{run}-120000": "RUNNING",
        f"{run}-120000-L131": "RUNNING",
        f"{run}-110000": "COMPLETED",
        f"{run}-extra-120000": "RUNNING",
        "other-120000": "RUNNING",
    }  # r1-extra is another run

    class Client:
        def list_workflow_instance_ids(self, page_size=None, continuation_token=None):
            return SimpleNamespace(instance_ids=list(state), continuation_token=None)

        def get_workflow_state(self, i, fetch_payloads=False):
            return SimpleNamespace(runtime_status=SimpleNamespace(name=state[i]))

        def pause_workflow(self, i):
            seen.append(("pause", i))
            state[i] = "SUSPENDED"

        def resume_workflow(self, i):
            seen.append(("resume", i))
            state[i] = "RUNNING"

    monkeypatch.setattr(target, "client", Client)
    monkeypatch.setattr(safety.threading, "Thread", lambda target, args: SimpleNamespace(start=lambda: target(*args)))
    safety.stop("Stop button", "test", run)
    assert sorted(seen) == [("pause", f"{run}-120000"), ("pause", f"{run}-120000-L131")]
    seen.clear()
    assert safety.resume() is True
    assert sorted(seen) == [("resume", f"{run}-120000"), ("resume", f"{run}-120000-L131")]
    assert not (tmp_path / run / "paused.json").exists()
    seen.clear()  # Stop with no run named (the command line): every run that has an instance going
    going = [i for i, st in state.items() if st == "RUNNING"]
    safety.stop("command line", "test")
    assert sorted(seen) == sorted(("pause", i) for i in going)
    seen.clear()
    safety.resume()
    assert sorted(seen) == sorted(("resume", i) for i in going)
    # A pause that never went out (the worker pausing was killed after it listed the instance):
    # no resume either, since a resume with no pause before it breaks the instance's replay.
    seen.clear()
    (tmp_path / run).mkdir(exist_ok=True)
    (tmp_path / run / "paused.json").write_text('{"instances": ["r1-120000"]}')
    safety.STOP.write_text("{}")
    safety.resume()
    assert seen == []


def test_an_instance_id_names_its_run():
    from lookagain.safety import run_of

    assert run_of("s0-look_again-025816") == "s0-look_again"
    assert run_of("s0-look_again-025816-L131-a2") == "s0-look_again"
    assert run_of("s0-look_again-baseline-101010") == "s0-look_again-baseline"
    assert run_of("live-001919-123456-L007") == "live-001919"
    assert run_of("not-an-instance") is None


def test_two_processes_writing_one_trace_keep_its_hash_chain_whole(tmp_path):
    import subprocess
    import sys

    code = (
        "import os; os.environ['LA_RUNS_DIR']=%r\n"
        "from lookagain import trace\n"
        "for i in range(300): trace.emit('both', 'i', 'step', 'x', n=i)\n"
    ) % str(tmp_path)
    ps = [subprocess.Popen([sys.executable, "-c", code], cwd=ROOT) for _ in range(2)]
    assert all(p.wait(60) == 0 for p in ps)
    lines = (tmp_path / "both" / "trace.jsonl").read_text().splitlines()
    recs = [json.loads(x) for x in lines]
    assert len(recs) == 600
    assert all(b["prev_hash"] == a["hash"] for a, b in zip(recs, recs[1:]))


def test_every_reason_the_code_writes_is_a_known_reason():
    import re
    from pathlib import Path

    from lookagain import trace

    src = "".join(p.read_text() for p in Path(trace.__file__).parent.glob("*.py"))
    assert set(re.findall(r'reason="([A-Z_]+)"', src)) <= trace.REASONS


def test_supplier_weeks_start_when_the_buyer_first_asks(monkeypatch):
    """Orders go out in one working day, which a run compresses into minutes. However long the
    ordering took, week 0 is the buyer's first look, so a slip still lands after the start."""
    c = TestClient(distributor.app)
    c.post("/admin/world", json={"world": "t-wk", "cfg": {"slips": {"2": 3}}})
    h = {"X-World": "t-wk"}
    c.post(
        "/orders",
        json={
            "po": "PO-W",
            "line": 2,
            "customer_ref": "PO-W-2",
            "mpn": bom.BY_LINE[2].mpn,
            "qty": 500,
            "unit_price": bom.BY_LINE[2].approved_price,
            "dist": "dk",
        },
        headers=h,
    )
    t = distributor.time.time()
    monkeypatch.setattr(
        distributor.time, "time", lambda: t + 50 * distributor.config.WEEK_S
    )  # ordering took "50 weeks"
    first = c.get("/deliveries", params={"po": "PO-W"}, headers=h).json()["orders"][0]
    assert first["week_now"] == 0 and not first["slipped"]
    monkeypatch.setattr(distributor.time, "time", lambda: t + 51.5 * distributor.config.WEEK_S)
    later = c.get("/deliveries", params={"po": "PO-W"}, headers=h).json()["orders"][0]
    assert later["slipped"] and later["eta_week"] > 3 and later["received"] < 500


def test_an_order_with_conditions_is_refused_when_price_or_stock_moved_and_takes_nothing():
    """The buyer can send the highest price it accepts and whether a backorder is allowed; the
    supplier checks them in the same step that takes the stock. Without them it takes any order."""
    c = TestClient(distributor.app)
    c.post("/admin/world", json={"world": "t-cond"})
    h = {"X-World": "t-cond"}
    p = bom.BY_LINE[123].approved_price
    c.post(
        "/admin/change",
        json={"world": "t-cond", "changes": [{"mpn": "EB1-ELE-123", "set": {"unit_price": p * 2, "stock": 1}}]},
    )
    order = {
        "po": "PO-C",
        "line": 123,
        "customer_ref": "PO-C-123",
        "mpn": "EB1-ELE-123",
        "qty": 500,
        "unit_price": p,
        "dist": "dk",
    }
    r = c.post("/orders", json={**order, "max_unit_price": p * 1.05, "backorder_ok": False}, headers=h)
    assert r.status_code == 409 and r.json()["stock"] == 1
    assert c.get("/orders", params={"po": "PO-C", "line": 123}, headers=h).json()["orders"] == []
    assert c.post("/orders", json=order, headers=h).status_code == 200  # no conditions: taken, 499 on backorder


def test_clear_to_build_needs_every_bom_line_in_full(monkeypatch):
    """An empty PO, a skipped line or a short order is never clear to build."""
    from types import SimpleNamespace

    from lookagain import activities as A
    from lookagain import graph, supplier

    full = [
        {
            "line": b.line,
            "qty": b.qty,
            "received": b.qty,
            "eta_week": 1.0,
            "promised_week": 1.0,
            "week_now": 2.0,
            "slipped": False,
            "order_id": b.line,
            "dist": "dk",
            "expedites": 0,
            "unit_price": 1.0,
        }
        for b in bom.BOM
    ]
    monkeypatch.setattr(graph, "save_deliveries", lambda *a: None)
    from lookagain import config

    run = f"ctb-{__import__('time').time_ns()}"
    (config.RUNS / run).mkdir(parents=True)
    (config.RUNS / run / "live-i").touch()

    def status(orders):
        monkeypatch.setattr(supplier, "call", lambda *a, **k: SimpleNamespace(json=lambda: {"orders": orders}))
        return A.delivery_status(None, {"run": run, "instance": "i", "po": "P", "week": 0})

    assert status(full)["done"] is True
    assert status([])["done"] is False
    assert status(full[1:])["done"] is False
    short = [dict(o) for o in full]
    short[5]["qty"] = short[5]["received"] = short[5]["qty"] - 1
    assert status(short)["done"] is False
    assert status(short + [short[5]])["done"] is False
    import pytest

    with pytest.raises(RuntimeError, match="Conflicting delivery"):
        status(short + [full[5]])
    remainder = dict(short[5], dist="alternate", qty=1, received=1)
    assert status(short + [remainder])["done"] is True
