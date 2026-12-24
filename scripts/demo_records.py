"""What scripts/build_demo.py and its parts read: a recorded run's files and the manager's cards in Relate."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lookagain import config, graph  # noqa: E402

AGENT_ORDER = {"Line matcher": 0, "Acknowledgement reader": 1, "Card writer": 2}  # the order they work in a run


def load_trace(run: str) -> list[dict]:
    return [json.loads(x) for x in (config.RUNS / run / "trace.jsonl").read_text().splitlines() if x.strip()]


def ask_card(ask_id: str) -> dict | None:
    rows = graph.run("MATCH (a:Ask {id: $id}) RETURN a.card AS card, a.by AS by, a.answer AS answer", id=ask_id)
    if not rows:
        return None
    r = rows[0]
    return {"card": json.loads(r["card"]), "by": r["by"], "answer": json.loads(r["answer"] or "null")}


def saved(run: str, name: str) -> dict | None:
    """One of a run's files, None when the run has none."""
    p = config.RUNS / run / name
    return json.loads(p.read_text()) if p.exists() else None


def needed(run: str, name: str) -> dict:
    """One of a run's files that has to be there."""
    return json.loads((config.RUNS / run / name).read_text())
