"""The committed scoreboard is what the scorer makes of the committed runs. The approvals live in Relate,
which is not running here, so what needs them (money and lines over approval) keeps its stored value."""
import json
from pathlib import Path

import pytest

from lookagain import config, score

RUNS = Path(__file__).resolve().parents[1] / "runs"
BOARD = json.loads((RUNS / "scoreboard.json").read_text())
NEEDS_APPROVALS = {"red", "red_total", "red_cypher", "red_agree"}


@pytest.mark.parametrize("saved", BOARD["baselines"] + BOARD["runs"], ids=lambda s: s["run"])
def test_the_scoreboard_is_worked_out_from_the_runs(monkeypatch, saved):
    monkeypatch.setattr(config, "RUNS", RUNS)
    monkeypatch.setattr(score.graph, "receipts", lambda po: {})
    monkeypatch.setattr(score.graph, "mirror_orders", lambda po, orders: None)
    monkeypatch.setattr(score.graph, "red_lines", lambda po: {
        "unapproved_lines": [], "overspend": [], "duplicate_orders": [], "silent_backorders": []})
    again = json.loads(json.dumps(score.score_run(saved["run"]), default=str))
    assert {k: v for k, v in again.items() if k not in NEEDS_APPROVALS} == {k: saved[k] for k in again if k not in NEEDS_APPROVALS}
    for k in ("duplicate_orders", "duplicate_lines"):
        assert again["red"][k] == saved["red"][k]
    assert saved["red_agree"]   # the graph's own count agreed when the run was scored
