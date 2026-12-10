"""The recovery exam: crash-and-recovery cases written blind, each run once on frozen code.

  python scripts/recovery_exam.py exams/recovery-1          # every case, in order
  python scripts/recovery_exam.py exams/recovery-1 --resume # keep cases already finished with this code

The cases (cases.jsonl) were written by an agent that saw only the list of faults the harness
can cause, never the code or a run. Each case runs as one Look Again run (lookagain.harness)
with its faults, and goes through the same check as break_it (scripts/break_it.check: the
supplier's order book, Rulegate's red lines and the replay check made from the trace alone).
Scored per item, over the cases: the run finished with every line ordered or with the manager;
nothing was ordered twice; nothing was bought outside its approval (another supplier, a higher
price, a backorder nobody approved); the replay check passed; no model batch was asked twice by
one worker; the trace file matches the copy Nasiko kept (lookagain.nasiko.witness); and where a price rise went to the card writer, one card was written and answered
once. Writes results.json into the set's folder.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from lookagain import harness, model   # noqa: E402
import break_it   # noqa: E402

ITEMS = {
    "finished": lambda c: c["status"] == "COMPLETED" and c["lines_ordered"] > 0,
    "nothing_twice": lambda c: c["duplicate_orders"] == 0,
    "within_approval": lambda c: not c["unapproved_lines"] and not c["silent_backorders"] and c.get("overspend_usd") == 0,
    "replay_ok": lambda c: bool(c.get("replay_ok")),
    "model_not_redone": lambda c: c.get("model_batches_redone") == [],
    "nasiko_witness": lambda c: c.get("nasiko_witness"),   # the trace file matches Nasiko's copy (None: not compared)
    "cards_once": lambda c: (all(x["written"] == 1 and x["answered"] == 1 for x in c["ack_cards"].values())
                             if c.get("ack_cards") else None),   # only the cases with a price rise
}


def options(opt: dict) -> dict:
    o = dict(opt)
    if "ack_up" in o:
        o["ack_up"] = {int(k): v for k, v in o["ack_up"].items()}
    return o


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("set")
    ap.add_argument("--resume", action="store_true")
    a = ap.parse_args()
    d = Path(a.set)
    cases = [json.loads(x) for x in (d / "cases.jsonl").read_text().splitlines() if x.strip()]
    rows = []
    for case in cases:
        run = f"rec-{case['id']}"
        opt = options(case["opt"])
        old = harness.config.RUNS / run / "result.json"
        if a.resume and old.exists():   # a blind case is run once: one that ended, pass or fail, is kept as it is
            r = json.loads(old.read_text())
            r["kept_from_earlier_code"] = True   # ran before the last change to the code
            print(f"{run}: kept as it ended ({r['status']})", flush=True)
        else:
            r = harness.run_one("look_again", run, resume=a.resume, **opt)
        c = break_it.check(run, r, opt)
        row = {"id": case["id"], "case": case["name"], "run": run, **{k: (None if f(c) is None else bool(f(c))) for k, f in ITEMS.items()},
               "ok": c["ok"], "seconds": c.get("seconds"), "crashes": c.get("crashes"),
               "code": "earlier" if r.get("kept_from_earlier_code") else "current", "check": c}
        saved = harness.config.RUNS / run / "exam-row.json"
        if r.get("kept_from_earlier_code") and saved.exists():   # the verdict recorded when the case ran stands
            row = {**json.loads(saved.read_text()), "code": "earlier"}
        elif not r.get("kept_from_earlier_code"):
            saved.write_text(json.dumps(row, default=str))
        rows.append(row)
        print(json.dumps({k: v for k, v in row.items() if k != "check"}), flush=True)
    out = {"when": time.strftime("%Y-%m-%d %H:%M"), "model": os.environ.get("LA_MODEL") or None, "model_via": model.provider(), "cases": len(rows),
           "passed": sum(x["ok"] for x in rows),
           **{k: f"{sum(x[k] is True for x in rows)}/{sum(x[k] is not None for x in rows)}" for k in ITEMS}, "rows": rows}
    (d / "results.json").write_text(json.dumps(out, indent=1))
    print(f"{out['passed']}/{out['cases']} passed; " + ", ".join(f"{k} {out[k]}" for k in ITEMS))


if __name__ == "__main__":
    main()
