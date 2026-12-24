"""The named faults of break_it.py on this machine, with the stand-in model: no key, no Nasiko, no Catalyst.

  scripts/stack.sh up && python scripts/local_faults.py --out faults.json     # every named case and the slow one
  python scripts/local_faults.py --out faults.json --only 1 18                # two of them (break_it.py --list)
  python scripts/local_faults.py --out faults.json --only 9 --repeat 20       # one of them 20 times more, under repeats

It shows that the workflow, the supplier's order book and the trace hold under each fault. It says nothing about a
real model: the plain rule answers every question to one. A case passes when the fault really happened, every line was
ordered once and inside its approval, the build is clear, one workflow instance did it all, and the replay check and
the supplier's book agree. The slow case waits until its approvals run out by the clock.

Dapr 1.17.21 can lock up when the only worker dies while a workflow step is being handed to it: it then takes no
worker any more. The case is written down as BLOCKED under earlier_attempts, the sidecar is started again, and the
case is made once more. Run the same command again to make only the cases that have not passed on this code.
Until every case has a result on this code, the results are in faults.partial.json and faults.json stays as it was.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import break_it  # noqa: E402
import exam_run  # noqa: E402
from code_id import code_sha256  # noqa: E402

from lookagain import config, harness, machine, replay, safety, settings, stops, target, trace  # noqa: E402

LIMITS = (
    "The stand-in answered in the model's place, and the supplier, the approvers and the clock are simulated. "
    "One run of each case on one computer, beside the runs under repeats."
)
CASE_FILES = ("break_it.py", "local_faults.py")
KEPT = ("missing_faults", "crashes", "lines_ordered", "duplicate_orders", "unapproved_lines", "silent_backorders")
KEPT += ("overspend_usd", "expedited_twice", "clear_to_build", "replay_ok", "status")


def judge(run: str, result: dict, opt: dict) -> dict:
    """break_it's own check, and what the supplier's book says, without the copy only Nasiko could give."""
    row = break_it.check(run, result, opt)
    problems = replay.supplier_problems(result, trace.read(run)) if result["status"] == "COMPLETED" else []
    out = {k: row.get(k) for k in KEPT} | {
        "run": run,
        "started": result["started"],
        "seconds": result["seconds"],
        "instances": len(result["instances"]),
        "supplier_problems": problems,
    }
    good = row["ok"] and row["clear_to_build"] is True and not problems and len(result["instances"]) == 1
    if stopped := stops.measure(config.RUNS / run):
        out |= {k: stopped[k] for k in ("sent_while_stopped", "next_step_held_after_s")}
        good = good and not stopped["sent_while_stopped"]
    if result.get("failure"):
        out["failure"] = result["failure"]
    return {**out, "verdict": "PASS" if good else "FAIL"}


def one(number: int, name: str, opt: dict, earlier: int) -> dict:
    """One case. A repeat gets a run name of its own: what the earlier attempt left must not be taken up."""
    run = f"fault-{number:02d}" + (f"-{earlier + 1}" if earlier else "")
    row = {"number": number, "case": name}
    try:
        return row | judge(run, harness.run_one("look_again", run, **opt), opt)
    except TimeoutError as e:
        return row | {"verdict": "FAIL", "failure": str(e)}
    except harness.BLOCKED_BY as e:
        return row | {"verdict": "BLOCKED", "failure": harness.why_blocked(e)}


def cases_sha256() -> str:
    """The cases and how they are judged: a result made with others is not taken over."""
    return hashlib.sha256(b"".join((ROOT / "scripts" / x).read_bytes() for x in CASE_FILES)).hexdigest()


def made_before(out: Path, code: str, cases: str) -> tuple[list[dict], list[dict], list[dict]]:
    """What earlier calls made on the same code and cases: the last result of each case, the attempts before it, and the
    repeats. A call that was cut left them in the partial file."""
    for f in (out.with_suffix(".partial.json"), out):
        old = json.loads(f.read_text()) if f.exists() else {}
        if (old.get("code_sha256"), old.get("cases_sha256")) == (code, cases):
            return old["runs"], old.get("earlier_attempts", []), old.get("repeats", [])
    return [], [], []


class Results:
    """The last result of every case made on this code. A failed one stays until the case is made again, and is
    then kept under earlier_attempts. Written down after each case, so a cut loses nothing."""

    def __init__(self, out: Path, wanted: int) -> None:
        self.out, self.wanted, self.began, self.code = out, wanted, time.time(), code_sha256()
        self.cases = cases_sha256()
        rows, self.earlier, self.repeats = made_before(out, self.code, self.cases)
        self.rows = {r["number"]: r for r in rows}

    def passed(self, number: int) -> bool:
        return self.rows.get(number, {}).get("verdict") == "PASS"

    def make(self, number: int, name: str, opt: dict) -> dict:
        if old := self.rows.get(number):
            self.earlier.append(old)
        self.rows[number] = row = self._run(number, name, opt)
        self.write()
        return row

    def repeat(self, number: int, name: str, opt: dict) -> None:
        """Once more, whatever the case's own result is. Every repeat is kept."""
        self.repeats.append(self._run(number, name, opt))
        self.write()

    def _run(self, number: int, name: str, opt: dict) -> dict:
        row = one(number, name, opt, sum(r["number"] == number for r in self.earlier + self.repeats))
        print(json.dumps(row), file=sys.stderr, flush=True)
        return row

    def whole(self) -> bool:
        return len(self.rows) == self.wanted and all(r["verdict"] in ("PASS", "FAIL") for r in self.rows.values())

    def write(self) -> dict:
        rows = [self.rows[n] for n in sorted(self.rows)]
        out = {**machine.stamp(self.began, time.time()), **machine.model_in_use(), "limits": LIMITS}
        out["started"] = min([out["started"], *(r["started"] for r in rows if "started" in r)])  # an earlier call's too
        out |= {"code_sha256": self.code, "cases_sha256": self.cases}
        out |= {"cases": len(rows), "passed": sum(r["verdict"] == "PASS" for r in rows)}
        out |= {"earlier_attempts": self.earlier, "repeats": self.repeats}
        where = safety.write_result(self.out, json.dumps({**out, "runs": rows}, indent=1) + "\n", self.whole())
        return {**out, "written_to": str(where)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, type=Path, help="where the results go once every case has one")
    ap.add_argument("--only", type=int, nargs="+", metavar="N", help="these cases")
    ap.add_argument(
        "--repeat", type=int, default=0, metavar="TIMES", help="run the --only cases again, this many times"
    )
    a = ap.parse_args()
    if a.repeat and not a.only:
        ap.error("--repeat needs --only")
    with exam_run.batch("local_faults"):
        return _batch(a)


def _batch(a: argparse.Namespace) -> int:
    settings.without_a_model()  # break_it.py runs a real model
    settings.put("LA_RUN_TYPE", "fault")
    every = list(enumerate(break_it.cases(0, 0)))
    results = Results(a.out, len(every))
    chosen = [every[i] for i in a.only] if a.only else every
    for number, (name, opt) in chosen * a.repeat:
        results.repeat(number, name, opt)
    for number, (name, opt) in [] if a.repeat else chosen:
        if results.passed(number):
            continue
        row = results.make(number, name, opt)
        if target.NO_WORKER in row.get("failure", ""):
            subprocess.run([ROOT / "scripts/stack.sh", "restart-dapr"], check=True, stdout=subprocess.DEVNULL)
            results.make(number, name, opt)
    out = results.write()
    print(json.dumps(out, indent=1))
    return 0 if all(r["verdict"] == "PASS" for r in (out["repeats"] if a.repeat else results.rows.values())) else 1


if __name__ == "__main__":
    sys.exit(main())
