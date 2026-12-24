"""How long each kind of step took in the recorded runs, as a table for docs/results.md.

  python scripts/step_times.py                 # every committed s0-* run
  python scripts/step_times.py s0-look_again   # only these runs

A step's time is what its activity took from call to answer, with the supplier's rate-limit waits and retries inside.
Waits are shortened by the run's time scale (10 in the recorded runs). Small counts are marked: read them as single
measurements, not as a spread.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lookagain import config, run_name  # noqa: E402

STEPS = (
    ("Offer read before the approval", "step", "read_offer:approval"),
    ("Offer read right before the order", "step", "read_offer:pre_order"),
    ("Model: match a batch of lines", "model", "match_lines"),
    ("Model: word a card", "model", "ask_card"),
    ("Rulegate: check one action", "rules", "check"),
    ("Order sent", "step", "submit_order"),
    ("Order looked up", "step", "lookup_order"),
)
SMALL = 20


def percentile(values: list[float], share: float) -> float:
    """The smallest value that at least this share of the values do not exceed (nearest rank)."""
    ranked = sorted(values)
    return ranked[max(0, math.ceil(share * len(ranked)) - 1)]


def times(runs: list[str], kind: str, name: str) -> list[float]:
    out = []
    for run in runs:
        for line in (config.RUNS / run / "trace.jsonl").read_text().splitlines():
            s = json.loads(line) if line.strip() else {}
            if s.get("kind") == kind and s.get("name") == name and s.get("ms") and not s.get("fallback"):
                out.append(float(s["ms"]))
    return out


def shown(ms: float) -> str:
    return f"{ms / 1000:.1f} s" if ms >= 1000 else f"{ms:.0f} ms" if ms >= 10 else f"{ms:.1f} ms"


def table(runs: list[str]) -> list[str]:
    lines = ["| Step | Count | Min | P50 | P75 | P90 | P95 | Max |", "|---|---|---|---|---|---|---|---|"]
    for label, kind, name in STEPS:
        got = times(runs, kind, name)
        if got:
            cells = [min(got), *(percentile(got, p) for p in (0.5, 0.75, 0.9, 0.95)), max(got)]
            few = " (few)" if len(got) < SMALL else ""
            lines.append(f"| {label} | {len(got)}{few} | " + " | ".join(shown(c) for c in cells) + " |")
    return lines


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("runs", nargs="*", type=run_name.finished)
    runs = ap.parse_args().runs or sorted(p.parent.name for p in config.RUNS.glob("s0-*/trace.jsonl"))
    print(f"Runs: {', '.join(runs)}\n")
    print("\n".join(table(runs)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
