"""The checks of tests/cases.toml that need more than one command: python scripts/verify_checks.py <name>."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lookagain import settings  # noqa: E402
from scripts import records_manifest  # noqa: E402

RUNS = ROOT / "runs"
# The recovery exam's two failures (exams/README.md): their records must keep failing.
KNOWN_TO_FAIL = {"rec-r1-23", "rec-r1-33"}
# What a results file says about the machine and the moment, not about the answers.
ABOUT_THE_RUN = {"commit", "dirty", "os", "python", "cpus", "load", "started", "ended", "prompt_version"}


def packed() -> list[str]:
    """Unpack records/ into a new temporary folder, replay each run from there, and compare the archives with
    their manifest."""
    with tempfile.TemporaryDirectory(prefix="look-again-") as d:
        for archive in sorted((ROOT / "records").glob("*.tar.gz")):
            with tarfile.open(archive) as tar:
                tar.extractall(d, filter="data")
        names = sorted(p.name for p in (Path(d) / "runs").iterdir())

        def replay(run: str) -> bool:
            env = settings.for_child(LA_RUNS_DIR=f"{d}/runs")
            argv = [sys.executable, "-m", "lookagain.replay", run, "--nasiko-saved"]
            return subprocess.run(argv, cwd=ROOT, env=env, capture_output=True).returncode == 0

        with ThreadPoolExecutor(max(1, min(4, (os.cpu_count() or 2) // 2))) as pool:
            failed = set()
            for run, ok in zip(names, pool.map(replay, names)):
                print(f"{run}: {'passed' if ok else 'failed'}")
                failed |= set() if ok else {run}
    print(f"{len(names)} runs replayed, {len(failed)} failed: {', '.join(sorted(failed)) or 'none'}")
    return (
        records_manifest.problems()
        + [f"{r}: failed, expected to pass" for r in sorted(failed - KNOWN_TO_FAIL)]
        + [
            f"{r}: passed, but its record shows an order it could not account for"
            for r in sorted(KNOWN_TO_FAIL - failed)
        ]
    )


EXAM_MODELS = ("gemini-4-hydrogen", "claude-sonnet-5-6", "claude-haiku-5-5")


def exams() -> list[str]:
    """Score every set again in a copy, so the stored files are never touched, and compare."""
    wrong, sets = [], 0
    with tempfile.TemporaryDirectory(prefix="look-again-") as d:
        asked = [(m, p) for m in EXAM_MODELS for p in sorted((ROOT / "exams").glob(f"**/blind-*/scores-{m}*.json"))]
        for name_of_model, stored in asked:
            copy = Path(d) / stored.parent.relative_to(ROOT)
            if not copy.exists():
                shutil.copytree(stored.parent, copy)
            (copy / stored.name).unlink()
            again = stored.stem.removeprefix(f"scores-{name_of_model}").removeprefix("-")
            argv = [sys.executable, "scripts/exam.py", str(copy), "--score-only", "--model", name_of_model]
            r = subprocess.run(argv + (["--again", again] if again else []), cwd=ROOT, capture_output=True, text=True)
            name = f"{stored.parent.name}/{stored.name}"
            print(f"{name}: scored again")
            sets += 1
            if r.returncode or not (copy / stored.name).exists():
                wrong.append(f"{name}: the scorer ended with code {r.returncode}")
                continue
            old, new = (json.loads(p.read_text()) for p in (stored, copy / stored.name))
            wrong += [
                f"{name}: {k} was stored as {old[k]}, the scorer now says {new.get(k)}"
                for k in old
                if k not in ABOUT_THE_RUN and old[k] != new.get(k)
            ]
    print(f"{sets} score files made again from their saved answers")
    return [w[:300] for w in wrong] or ([] if sets else ["no exam found"])


def vetoes() -> list[str]:
    """One order sent twice, or one bought without approval, fails everything else."""
    score = json.loads((RUNS / "scoreboard.json").read_text())
    ours = [r for r in score["runs"] if r["mode"] == "look_again"]
    broken = json.loads((RUNS / "break_it.json").read_text())["runs"]
    red = [(r["run"], r["red"]) for r in ours] + [(r["run"], r) for r in broken]
    wrong = []
    for name, field in (
        ("order placed twice", "duplicate_orders"),
        ("order without approval", "unapproved_lines"),
        ("money above the approval", "overspend_usd"),
        ("backorder nobody accepted", "silent_backorders"),
    ):
        hits = [f"{run}: {name}: {r[field]}" for run, r in red if r[field]]
        print(f"{'VETO' if hits else 'none'}  {name} ({len(red)} runs)")
        wrong += hits
    return wrong or ([] if red else ["no recorded run found"])


def rule_removed() -> list[str]:
    from lookagain import whatif

    flips = whatif.flipped("s0-look_again", "lookup-before-resend")["flips"]
    got = [(x["line"], x["now"]) for x in flips]
    print(f"decisions that change without the rule: {got}")
    return [] if got == [(123, "allow")] else [f"expected line 123 to be allowed again, got {got}"]


def _git(*argv: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(ROOT), *argv], capture_output=True, text=True)


def _made_by(f: Path, row: dict) -> str:
    """The frozen list of an exam set, or the hash the result carries, says exactly what ran. Without one the commit
    does, unless it had uncommitted changes (`dirty`): then it does not say what ran."""
    from scripts import exam_set
    from scripts.code_id import code_sha256

    if (f.parent / "frozen.sha256").exists():
        return "other code" if exam_set.frozen_faults(f.parent) else "this code"
    if row.get("code_sha256"):
        return "this code" if row["code_sha256"] == code_sha256(ROOT) else "other code"
    if not (commit := row.get("commit")):
        return "no commit recorded"
    same = not row.get("dirty") and _git("diff", "--quiet", commit, "--", "lookagain", "policy").returncode == 0
    return "this code" if same else "other code"


def same_code() -> list[str]:
    """Which stored results were made by other code than the one that is here now. A set in exams/seen/ is there
    because the code went on after it, so it is counted and not called wrong."""
    single = ("scoreboard", "break_it", "local-faults", "local-live", "response-times")
    files = [*(RUNS / f"{x}.json" for x in single), *sorted(RUNS.glob("s0-*/result.json"))]
    files += sorted((ROOT / "exams").glob("**/scores-*.json"))
    count = {"this code": 0, "other code": 0, "no commit recorded": 0}
    wrong = []
    for f in files:
        state = _made_by(f, json.loads(f.read_text()))
        count[state] += 1
        print(f"{state:20} {f.relative_to(ROOT)}")
        if state == "other code" and "seen" not in f.parts:
            wrong.append(f"{f.relative_to(ROOT)} was made by other code")
    print(", ".join(f"{v} from {k}" if k != "no commit recorded" else f"{v} with {k}" for k, v in count.items()))
    return wrong


def crash_run() -> list[str]:
    """The run scripts/crash_run.sh just made: one kill, the same instance finished, nothing on the red lines."""
    from lookagain import config

    r = json.loads((config.RUNS / "crash-run" / "result.json").read_text())
    kills = [e for e in r["events"] if e["what"] == "crash"]
    lines = [(o["line"], o["dist"]) for o in r["orders"]]
    print(f"{len(kills)} kill, instances {r['instances']}, {len(lines)} orders, {r['seconds']} s, {r['status']}")
    wrong = [] if r["status"] == "COMPLETED" else [f"the run ended as {r['status']}"]
    if len(kills) != 1 or len(r["instances"]) != 1:
        wrong.append("expected one kill and one workflow instance")
    if not ((r["output"] or {}).get("build") or {}).get("clear_to_build"):
        wrong.append("the build is not clear to start")
    return wrong + [f"line {x} was ordered twice" for x in sorted({x for x in lines if lines.count(x) > 1})]


CHECKS = {
    "crash-run": crash_run,
    "packed": packed,
    "exams": exams,
    "vetoes": vetoes,
    "rule-removed": rule_removed,
    "same-code": same_code,
}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("check", choices=sorted(CHECKS))
    wrong = CHECKS[ap.parse_args().check]()
    for w in wrong:
        print(f"WRONG  {w}")
    return 1 if wrong else 0


if __name__ == "__main__":
    raise SystemExit(main())
