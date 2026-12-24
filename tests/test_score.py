"""The committed scoreboard is what the scorer makes of the committed runs. The approvals live in Relate,
which is not running here, so what needs them (money and lines over approval) keeps its stored value."""

import json
from collections import Counter
from pathlib import Path

import pytest

from lookagain import config, score

RUNS = Path(__file__).resolve().parents[1] / "runs"
BOARD = json.loads((RUNS / "scoreboard.json").read_text())
ADDED_LATER = {"baseline", "extra_vs_baseline"}  # main() compares the way with its own no-crash run
NEEDS_APPROVALS = {"red", "red_total", "red_cypher", "red_agree"}


@pytest.mark.parametrize("saved", BOARD["baselines"] + BOARD["runs"], ids=lambda s: s["run"])
def test_the_scoreboard_is_worked_out_from_the_runs(monkeypatch, saved):
    monkeypatch.setattr(config, "RUNS", RUNS)
    monkeypatch.setattr(score.graph, "receipts", lambda po: {})
    monkeypatch.setattr(score.graph, "mirror_orders", lambda po, orders: None)
    monkeypatch.setattr(
        score.graph,
        "red_lines",
        lambda po: {"unapproved_lines": [], "overspend": [], "duplicate_orders": [], "silent_backorders": []},
    )
    again = json.loads(json.dumps(score.score_run(saved["run"]), default=str))
    assert set(again) - set(saved) <= {"commit"}  # the runs were scored before results named their commit
    assert {k: v for k, v in again.items() if k in saved and k not in NEEDS_APPROVALS} == {
        k: v for k, v in saved.items() if k not in NEEDS_APPROVALS | ADDED_LATER
    }
    for k in ("duplicate_orders", "duplicate_lines"):
        assert again["red"][k] == saved["red"][k]
    assert saved["red_agree"]  # the graph's own count agreed when the run was scored


def order(line=1, dist="dk", qty=10, price=1.0, backorder=0):
    return {"line": line, "dist": dist, "qty": qty, "charged_unit_price": price, "backorder": backorder}


APPROVED = {1: {"unit_price": 1.0, "ppv": 0.05, "approved_total": 10.0}}


@pytest.mark.parametrize(
    ("orders", "receipts", "red"),
    [
        ([order()], APPROVED, {}),
        ([order(price=1.04)], {1: {**APPROVED[1], "approved_total": 10.5}}, {}),
        ([order(price=1.2)], APPROVED, {"unapproved_lines": [1], "overspend_usd": 2.0, "overspend_lines": [1]}),
        ([order()], {}, {"unapproved_lines": [1], "overspend_usd": 10.0, "overspend_lines": [1]}),
        (
            [order(), order()],
            APPROVED,
            {"duplicate_orders": 1, "duplicate_lines": [1], "overspend_usd": 10.0, "overspend_lines": [1]},
        ),
        ([order(backorder=5)], APPROVED, {"silent_backorders": [1]}),
        ([order(backorder=5)], {1: {**APPROVED[1], "backorder_ok": True}}, {}),
        (  # the second supplier's higher price, chosen by the manager
            [order(dist="alt", price=1.2)],
            {1: {**APPROVED[1], "decision_dists": ["alt"], "approved_total": 12.0}},
            {},
        ),
    ],
)
def test_each_red_line_is_counted_from_the_suppliers_record(orders, receipts, red):
    none = {
        "unapproved_lines": [],
        "overspend_usd": 0.0,
        "overspend_lines": [],
        "duplicate_orders": 0,
        "duplicate_lines": [],
        "silent_backorders": [],
    }
    assert score.red_lines(orders, receipts) == none | red


def row(ts, kind, name, line=131, status="200", reason=None):
    return {"ts": ts, "kind": kind, "name": name, "line": line, "status": status, "reason": reason}


def test_a_call_repeated_after_the_crash_counts_unless_it_has_a_reason():
    before = [row(1, "tool", "read_offer:bom"), row(2, "tool", "submit_order")]
    again = [row(11, "tool", "read_offer:bom"), row(12, "tool", "submit_order")]
    assert Counter(c["call"] for c in score.needless_calls(before + again, 10)) == {
        "read_offer:bom": 1,
        "submit_order": 1,
    }
    why = [row(10.5, "step", "read_offer:pre_order", reason="PRE_ORDER_READ"), row(11, "tool", "read_offer:pre_order")]
    assert score.needless_calls([*before, *why], 10) == []


def test_a_changed_line_ordered_on_old_data_is_stale():
    sent = row(12, "step", "submit_order", status="ok")
    assert score.stale_lines([sent], 10) == [131]
    assert score.stale_lines([row(11, "tool", "read_offer:pre_order"), sent], 10) == []
    assert score.stale_lines([row(9, "tool", "read_offer:pre_order"), sent], 10) == [131]
