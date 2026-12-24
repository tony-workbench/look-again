"""The recovery exam: crash-and-recovery cases written blind, each run once on frozen code.

  python scripts/recovery_exam.py exams/recovery-2          # every case, in order
  python scripts/recovery_exam.py exams/recovery-2 --resume # after a cut: go on with the cases that never began

A case is written down as begun before it starts, in runs/exam-cases/. One that ran out of time, or was cut or
blocked after its workflow began, has had its one run: it counts as FAIL and is not made again.

The cases (cases.jsonl) were written by an agent that saw only the list of faults the harness
can cause, never the code or a run. Each case runs as one Look Again run (lookagain.harness)
with its faults, and goes through the same check as break_it (scripts/break_it.check: the
supplier's order book, Rulegate's red lines and the replay check made from the trace alone).
Scored per item, over the cases: the run finished with every line ordered or with the manager;
nothing was ordered twice; nothing was bought outside its approval (another supplier, a higher
price, a backorder nobody approved); the replay check passed; no model batch was asked twice by
one worker; the trace file matches the copy Nasiko kept (lookagain.nasiko.witness); and where a price
rise went to the card writer, one card was written and answered once. Progress goes to stderr; the
summary to stdout and, once every case has run, to results.json in the set's folder, with the times and the
machine of every session it took (`sessions`). A case is PASS,
FAIL, BLOCKED (a service or the model did not answer) or NOT RUN (after a blocked one).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from collections import Counter
from dataclasses import fields
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import break_it  # noqa: E402
import exam_run  # noqa: E402

from lookagain import config, harness, harness_options, machine, run_name, safety, settings, trace  # noqa: E402
from lookagain.log import utc_now  # noqa: E402

ITEMS = {
    "finished": lambda c: (
        c["status"] == "COMPLETED" and c["lines_ordered"] + c.get("lines_with_manager", 0) >= len(break_it.LINES)
    ),
    "nothing_twice": lambda c: c["duplicate_orders"] == 0,
    "within_approval": lambda c: (
        not c["unapproved_lines"] and not c["silent_backorders"] and c.get("overspend_usd") == 0
    ),
    "replay_ok": lambda c: bool(c.get("replay_ok")),
    "model_not_redone": lambda c: c.get("model_batches_redone") == [],
    "nasiko_witness": lambda c: c.get("nasiko_witness"),  # the trace file matches Nasiko's copy (None: not compared)
    "cards_once": lambda c: (
        all(x["written"] == 1 and x["answered"] == 1 for x in c["ack_cards"].values()) if c.get("ack_cards") else None
    ),  # only the cases with a price rise
}


def options(opt: dict) -> dict:
    o = dict(opt)
    if "ack_up" in o:
        o["ack_up"] = {int(k): v for k, v in o["ack_up"].items()}
    return o


def load_cases(folder: Path) -> list[dict]:
    """The set's cases, checked before anything runs: an id used twice, or an option the harness does not
    have, stops the exam here and not halfway."""
    cases = [json.loads(x) for x in (folder / "cases.jsonl").read_text().splitlines() if x.strip()]
    twice = [i for i, n in Counter(c["id"] for c in cases).items() if n > 1]
    known = {f.name for f in fields(harness_options.Options)}
    unknown = sorted({k for c in cases for k in c["opt"]} - known)
    for c in cases:
        run_name.checked(f"rec-{c['id']}")
    if not cases or twice or unknown:
        raise ValueError(f"{len(cases)} cases, ids used twice: {twice}, unknown options: {unknown}")
    return cases


def begun_folder(d: Path) -> Path:
    """Where the set's cases are written down, by what is in them: a copy or a new name is still the same set.
    It is outside the runs' own folders, which are emptied when a run starts."""
    name = hashlib.sha256((d / "cases.jsonl").read_bytes()).hexdigest()[:16]
    return config.RUNS / "exam-cases" / name


def _began(run: str, since: float) -> bool:
    """Whether the run's workflow did anything after `since`; the harness's own first record does not count."""
    return any(t["ts"] >= since and t["kind"] != "run" for t in trace.read(run))


def _still_to_run(case: dict, begun: Path) -> bool:
    """Whether the case has its one run left: never started, or cut before its workflow did anything."""
    note = begun / f"{case['id']}.json"
    if not note.exists():
        return True
    old = json.loads(note.read_text())
    return "row" not in old and "at" in old and not _began(f"rec-{case['id']}", old["at"])


def one(case: dict, begun: Path) -> dict:
    """The case's one run, or what is known of it when it has had it."""
    note = begun / f"{case['id']}.json"
    row = {"id": case["id"], "case": case["name"], "run": f"rec-{case['id']}"}
    failed = {**row, **dict.fromkeys(ITEMS, False), "ok": False, "verdict": "FAIL"}
    if not _still_to_run(case, begun):
        old = json.loads(note.read_text())
        cut = {**failed, "failure": "cut after it was started; a blind case is run once"}
        return {**old["row"], "code": "earlier"} if "row" in old else cut
    t = time.time()
    began = {"started": utc_now(t), "at": t, "id": case["id"]}
    safety.write_whole(note, json.dumps(began))
    try:
        row = _run(case, row)
    except TimeoutError as e:
        row = {**failed, "failure": str(e)}
    except harness.BLOCKED_BY as e:
        why = harness.why_blocked(e)
        if not _began(row["run"], t):
            note.unlink()  # nothing of the case was seen or done: it still has its run
            return {**row, "ok": False, "verdict": "BLOCKED", "failure": why}
        row = {**failed, "failure": f"blocked after it began, and a blind case is run once: {why}"}
    safety.write_whole(note, json.dumps({**began, "row": row}, default=str))
    return row


def _run(case: dict, row: dict) -> dict:
    run, opt = row["run"], options(case["opt"])
    r = harness.run_one("look_again", run, **opt)
    c = break_it.check(run, r, opt)
    said = {k: f(c) for k, f in ITEMS.items()}
    row |= {k: None if v is None else bool(v) for k, v in said.items()}
    row |= {"ok": c["ok"], "verdict": "PASS" if c["ok"] else "FAIL", "seconds": c.get("seconds")}
    row |= {"crashes": c.get("crashes"), "code": "current", "commit": r.get("commit")}
    return row | {"started": r.get("started"), "ended": r.get("ended"), "check": c}


def run_all(cases: list[dict], begun: Path, max_calls: int | None = None) -> list[dict]:
    rows: list[dict] = []
    calls = 0
    for case in cases:
        if (rows and rows[-1]["verdict"] in ("BLOCKED", "NOT RUN")) or (max_calls is not None and calls >= max_calls):
            row = {"id": case["id"], "case": case["name"], "ok": False, "verdict": "NOT RUN"}
        else:
            since = time.time()
            row = one(case, begun)
            calls += break_it.model_calls(row["run"], since)
            row.setdefault("verdict", "PASS" if row["ok"] else "FAIL")
        rows.append(row)
        print(json.dumps({k: v for k, v in row.items() if k != "check"}), file=sys.stderr, flush=True)
    return rows


class _Sessions:
    """The times, code and machine of every call that ran cases of this set, kept beside the cases begun."""

    def __init__(self, begun: Path) -> None:
        self.file = begun / "sessions.jsonl"  # not .json: those are the cases
        old = self.file.read_text().splitlines() if self.file.exists() else []
        self.rows = [json.loads(x) for x in old]

    def _write(self, started: float, ended: float | None) -> None:
        self.rows.append(machine.stamp(started, ended))
        safety.write_whole(self.file, "".join(json.dumps(x) + "\n" for x in self.rows))

    def begin(self, started: float) -> None:
        self._write(started, None)

    def end(self, started: float) -> None:
        """A session that was killed has no end."""
        self.rows.pop()
        self._write(started, time.time())


def main() -> int:
    ap = argparse.ArgumentParser(description="Crash-and-recovery cases written blind, each run once.")
    ap.add_argument("set")
    ap.add_argument("--resume", action="store_true", help="go on with the cases of this set that never began")
    ap.add_argument("--max-calls", type=int, metavar="N", help="start no further case after N model calls")
    a = ap.parse_args()
    d = Path(a.set)
    if (d / "results.json").exists():
        sys.exit(f"{d} has results already: a set is run once")
    try:
        cases = load_cases(d)
    except (OSError, ValueError, KeyError) as e:
        sys.exit(f"BLOCKED: {d}/cases.jsonl cannot be used: {e}")
    begun = begun_folder(d)
    begun.mkdir(parents=True, exist_ok=True)
    try:
        with exam_run.alone(begun):
            return _exam(a, d, cases, begun)
    except exam_run.Stopped as e:
        sys.exit(f"BLOCKED: {e}")


def _exam(a: argparse.Namespace, d: Path, cases: list[dict], begun: Path) -> int:
    if (d / "results.json").exists():
        sys.exit(f"{d} has results already: a set is run once")
    if any(begun.glob("*.json")) and not a.resume:
        sys.exit(f"{d} was started before and a case is run once: go on with --resume")
    break_it.check_room(sum(_still_to_run(c, begun) for c in cases))
    settings.put("LA_RUN_TYPE", "exam")
    started, sessions = time.time(), _Sessions(begun)
    sessions.begin(started)
    try:
        rows = run_all(cases, begun, a.max_calls)
    finally:
        sessions.end(started)
    out = {
        **sessions.rows[-1],
        "started": sessions.rows[0]["started"],
        "sessions": sessions.rows,
        **machine.model_in_use(),
        "limits": machine.LIMITS["runs"],
        "when": utc_now(),
        "cases": len(rows),
        "passed": sum(x["ok"] for x in rows),
        "verdicts": dict(Counter(x["verdict"] for x in rows)),
        **{k: f"{sum(x.get(k) is True for x in rows)}/{sum(x.get(k) is not None for x in rows)}" for k in ITEMS},
    }
    blocked = [x for x in rows if x["verdict"] in ("BLOCKED", "NOT RUN")]
    if not blocked:  # a set cut short has no result; --resume goes on from the first case that did not run
        safety.write_whole(d / "results.json", json.dumps({**out, "rows": rows}, indent=1, default=str))
    print(json.dumps(out, indent=1))
    return 2 if blocked else 0 if out["passed"] == out["cases"] else 1


if __name__ == "__main__":
    sys.exit(main())
