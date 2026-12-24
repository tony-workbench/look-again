"""The demo shows no calendar date and no time of day: the data it is built from holds none.
Seconds counted from the run's start are fine; dates and absolute timestamps are not."""

import json
import re
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "demo" / "data"
ISO = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
CLOCK = re.compile(r"\b\d{1,2}:\d{2}(:\d{2})?\s*(AM|PM|UTC|Z)?\b")


def _walk(x, path=""):
    if isinstance(x, dict):
        for k, v in x.items():
            yield from _walk(v, f"{path}.{k}")
    elif isinstance(x, list):
        for i, v in enumerate(x):
            yield from _walk(v, f"{path}[{i}]")
    else:
        yield path, x


def test_no_dates_or_clock_times_in_the_demo_data():
    bad = []
    for f in sorted(DATA.glob("*.json")):
        for p, v in _walk(json.loads(f.read_text())):
            if isinstance(v, str) and (ISO.search(v) or CLOCK.search(v)):
                bad.append(f"{f.name}{p}: {v[:60]}")
            if isinstance(v, (int, float)) and not isinstance(v, bool) and 1.5e9 < v < 2.2e9:
                bad.append(f"{f.name}{p}: {v} (an epoch timestamp)")
    assert not bad, bad[:10]


def test_the_page_writes_no_date():
    src = (DATA.parent / "app.js").read_text()
    assert not re.search(r"toLocale(Date|Time)String|new Date\(|getFullYear|getHours", src)


def test_the_approvals_screen_is_the_recorded_runs_own_record():
    """Every question on the approvals shown in the run are one the main run asked, with who answered and how;
    the deputy rows come from the break run where nobody answered."""
    import json

    from lookagain import config

    runs = DATA.parents[1] / "runs"  # the recorded runs in the repo (tests point LA_RUNS_DIR elsewhere)
    ap = json.loads((DATA / "approvals.json").read_text())
    r = json.loads((runs / "s0-look_again/result.json").read_text())
    assert [(a["event"], a["by"]) for a in ap["asks"]] == [(m["event"], m["answer"]["by"]) for m in r["manager"]]
    t0 = r["events"][0]["ts"]
    assert all(abs(a["asked_s"] - (m["asked_at"] - t0)) < 0.1 for a, m in zip(ap["asks"], r["manager"]))
    nb = json.loads((runs / "break-13/result.json").read_text())
    assert [x["by"] for x in ap["nobody"]] == [m["answer"]["by"] for m in nb["manager"][:2]]
    assert ap["policy"]["deputy_h"] == config.ESCALATE_AFTER_S / 3600


def test_the_approval_examples_match_the_recorded_break_runs():
    runs = DATA.parents[1] / "runs"
    approvals = json.loads((DATA / "approvals.json").read_text())

    brakes = approvals["brakes"]
    result = json.loads((runs / brakes["run"] / "result.json").read_text())
    events = result["events"]
    stop = next(event for event in events if event["what"] == "stop_pressed")
    assert stop["by"] == f"breaker:{brakes['tripped']}"
    assert brakes["tripped"] in {item["id"] for item in brakes["list"]}
    kinds = ["stop_pressed", "crash", "restart", "resumed", "finished"]
    recorded = [event for event in events if event["ts"] >= stop["ts"] and event["what"] in kinds]
    assert [step["kind"] for step in brakes["steps"]] == [event["what"] for event in recorded] == kinds
    assert [step["s"] for step in brakes["steps"]] == [round(event["ts"] - events[0]["ts"], 1) for event in recorded]

    price = approvals["price"]
    result = json.loads((runs / price["run"] / "result.json").read_text())
    answer = next(item for item in result["manager"] if item["event"] == f"ack_review_{price['line']}")
    assert price["answer"] == answer["answer"]
    assert price["waited_s"] == round(answer["ts"] - answer["asked_at"], 1)
    assert price["now"]["unit_price"] > price["approved"]["unit_price"]
    assert {option["id"] for option in price["options"]} == {"dispute", "accept"}


def test_published_receipt_matches_saved_supplier_and_nasiko_evidence(monkeypatch):
    from scripts import build_demo

    monkeypatch.setattr(build_demo.config, "RUNS", DATA.parents[1] / "runs")
    saved = json.loads((DATA / "flow.json").read_text())["proof"]
    assert saved == build_demo.flow(build_demo.MAIN)["proof"]
    assert saved["nasiko_records"] == saved["records"] > 0
    assert saved["receipt"]["sent_by"] != saved["receipt"]["found_by"]
