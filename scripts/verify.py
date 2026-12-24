"""Run the checks in tests/cases.toml and write a report: scripts/verify.sh [--quick] [--only ID ...] [--strict] [--list]

Needs no account, no key and no running service. Each case ends as PASS, FAIL or NOT RUN with the reason; the last
line says ALL CHECKS PASSED only when every case ran. The report goes to runs/verify/<time>/: one log per case and
report.json with the commit, the state of the tree, tool versions, every result, and the Git hash of every file
that was checked. A slow case is left to finish: only one that says nothing for 20 minutes, or is still running after
3 hours, is stopped. Its log is written as the case speaks, so it shows how far it came. scripts/publish.py and hooks/ read it: a commit counts as checked when its files are those files.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import time
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lookagain import settings  # noqa: E402
from lookagain.log import utc_now  # noqa: E402
from scripts import browser  # noqa: E402

CASES = ROOT / "tests" / "cases.toml"
REPORTS = ROOT / "runs" / "verify"
KEEP_REPORTS = 20
QUIET_S = 20 * 60  # a case that has said nothing for so long stands still; a slow one still speaks
CAP_S = 3 * 3600  # and none is waited for longer than this
COUNTS = re.compile(r"(\d+) (passed|failed|skipped|errors?|xfailed|deselected)\b")
SKIPPED = re.compile(r"^SKIPPED \[(\d+)\] \S+ (.*)$", re.M)


@dataclass(frozen=True)
class Case:
    id: str
    layer: str
    tier: str
    what: str
    run: list[str]
    speed: str = "full"
    needs: list[str] = field(default_factory=list)
    overlap: list[str] = field(default_factory=list)
    fails: bool = False
    note: str = ""
    may_skip: dict[str, str] = field(default_factory=dict)  # words in a skipped test's line -> why that is fine


@dataclass
class Result:
    id: str
    layer: str
    tier: str
    state: str  # PASS, FAIL, NOT RUN
    seconds: float = 0.0
    code: int | None = None
    counts: dict[str, int] = field(default_factory=dict)
    why: str = ""
    skipped: list[str] = field(default_factory=list)
    log: str = ""


def cases() -> list[Case]:
    return [Case(**c) for c in tomllib.loads(CASES.read_text())["case"]]


# --- tools ----------------------------------------------------------------------------------------------


def dev_tools() -> dict[str, str]:
    """The checking tools and their versions, from pyproject.toml's dev group."""
    group = tomllib.loads((ROOT / "pyproject.toml").read_text())["dependency-groups"]["dev"]
    return dict(x.split("==") for x in group)


def tool(name: str) -> list[str] | None:
    """How to start a dev tool at its pinned version: installed beside this Python, else through uvx."""
    package = {"shellcheck": "shellcheck-py"}.get(name, name)
    version = dev_tools()[package]
    beside = Path(sys.executable).parent / name
    for path in (str(beside) if beside.exists() else None, shutil.which(name)):
        if path and version.rsplit(".", 1)[0] in _first_line(path, "--version"):
            return [path]
    if shutil.which("uvx"):
        return ["uvx", "--quiet", "--from", f"{package}=={version}", name]
    return None


def _first_line(*argv: str) -> str:
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=60, cwd=ROOT)
    except (OSError, subprocess.SubprocessError):
        return ""
    lines = [x for x in (r.stdout or r.stderr).splitlines() if x.strip()]
    return " ".join(lines[:2])[:120]


def _starts(program: str) -> bool:
    try:
        return subprocess.run([program, "--version"], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def lacking(need: str) -> str:
    """'' when the need is met, else what to do about it."""
    if need == "browser":
        found = browser.find()
        if not found:
            return "no Chromium found; set CHROME to one"
        return "" if _starts(found) else f"{found} does not start; set CHROME to another Chromium"
    if need in ("package.json", "node_modules"):
        return "" if (ROOT / need).exists() else f"{need} is missing; run npm ci"
    return "" if shutil.which(need) else f"{need} is not installed"


def command(case: Case) -> list[str] | None:
    """The case's command with its placeholders filled; None when its tool cannot be had."""
    shell = [
        str(p.relative_to(ROOT))
        for p in [*sorted((ROOT / "scripts").glob("*.sh")), *sorted((ROOT / "hooks").glob("*-*"))]
    ]
    first, *rest = case.run
    if first == "python":
        start: list[str] | None = [sys.executable]
    else:
        package = {"shellcheck": "shellcheck-py"}.get(first, first)
        start = tool(first) if package in dev_tools() else [first]
    if start is None:
        return None
    args: list[str] = []
    for a in rest:
        args += shell if a == "{shell}" else [a.replace("{python}", sys.executable)]
    return start + args


# --- one case -------------------------------------------------------------------------------------------


def run_case(case: Case, logs: Path, env: dict[str, str]) -> Result:
    out = Result(case.id, case.layer, case.tier, "NOT RUN")
    if missing := [m for n in case.needs if (m := lacking(n))]:
        out.why = "; ".join(missing)
        return out
    argv = command(case)
    if argv is None:
        out.why = f"{case.run[0]} is not installed: pip install --require-hashes -r requirements-dev.txt"
        return out
    given = {"CHROME": browser.find() or ""} if "browser" in case.needs else {}  # the one `lacking` tried
    log, begun = logs / f"{case.id}.log", time.monotonic()
    out.log = str(log.relative_to(ROOT))
    try:
        out.code, stopped = watch(argv, log, env | given | {"PYTHONUNBUFFERED": "1"})
    except FileNotFoundError:
        out.why = f"{argv[0]} is not installed"
        return out
    text = log.read_text(errors="replace")
    if stopped:
        last = next((x.strip() for x in reversed(text.splitlines()) if x.strip()), "nothing")
        out.why = f"{stopped}; the last line of its log: {last[:300]}"
    out.seconds = round(time.monotonic() - begun, 1)
    out.counts = {k.rstrip("s") if k == "errors" else k: int(n) for n, k in COUNTS.findall(_summary(text))}
    out.skipped = [f"{n} skipped: {why}" for n, why in SKIPPED.findall(text)]
    good = out.code is not None and (out.code != 0) == case.fails
    out.state = "PASS" if good else "FAIL"
    if not good and not out.why:
        out.why = "passed, but it must fail" if case.fails else _last_words(text, out.code)
    return out


def watch(argv: list[str], log: Path, env: dict[str, str]) -> tuple[int | None, str]:
    """Run a command with its output going straight into the log: its exit code, or None and why it was stopped."""
    with log.open("wb") as to:
        p = subprocess.Popen(
            argv,
            cwd=ROOT,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=to,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    begun = spoke = time.monotonic()
    size = 0
    try:
        while True:
            try:
                return p.wait(timeout=min(1.0, QUIET_S / 4)), ""
            except subprocess.TimeoutExpired:
                now = time.monotonic()
            if (here := log.stat().st_size) != size:
                size, spoke = here, now
            if now - begun > CAP_S:
                return None, f"over {CAP_S / 3600:g} h"
            if now - spoke > QUIET_S:
                return None, f"no output for {QUIET_S / 60:g} min"
    finally:
        if p.returncode is None:
            _stop(p)


def _stop(p: subprocess.Popen[bytes]) -> None:
    """End a command and everything it started: they share its process group."""
    for how, wait in ((signal.SIGTERM, 10), (signal.SIGKILL, 10)):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(p.pid, how)
        with contextlib.suppress(subprocess.TimeoutExpired):
            p.wait(timeout=wait)


def _summary(text: str) -> str:
    """pytest's last line, the only place counts are read from."""
    lines = [x for x in text.splitlines() if re.search(r"\d+ (passed|failed|error)", x) and " in " in x]
    return lines[-1] if lines else ""


def _last_words(text: str, code: int | None) -> str:
    said = [x.strip() for x in text.splitlines() if x.strip()]
    marked = [x for x in said if re.match(r"(WRONG|FAILED|ERROR|error)\b", x)]
    return f"exit code {code}: " + "; ".join((marked or said)[-3:])[:400]


# --- the report -----------------------------------------------------------------------------------------


def git(*argv: str, stdin: str | None = None) -> str:
    r = subprocess.run(["git", "-C", str(ROOT), *argv], capture_output=True, text=True, input=stdin)
    return r.stdout if r.returncode == 0 else ""


def file_hashes() -> dict[str, str]:
    """Git's hash of every file that is tracked or would be: path -> blob id."""
    listed = git("ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0")
    paths = sorted({p for p in listed if p and (ROOT / p).is_file() and "\n" not in p})
    ids = git("hash-object", "--stdin-paths", stdin="\n".join(paths) + "\n").split()
    return dict(zip(paths, ids, strict=True)) if ids else {}


def versions() -> dict[str, str]:
    asked = {
        "node": ("node", "--version"),
        "relate": ("relate", "--version"),
        "redis": ("redis-server", "--version"),
        "ffmpeg": ("ffmpeg", "-version"),
        "git": ("git", "--version"),
    }
    found = {k: _first_line(*v) if shutil.which(v[0]) else "not installed" for k, v in asked.items()}
    return {"python": platform.python_version(), **found, **dev_tools()}


def machine() -> dict[str, object]:
    load = [round(x, 1) for x in os.getloadavg()] if hasattr(os, "getloadavg") else None
    return {"os": platform.platform(), "cpus": os.cpu_count(), "load": load}


def tidy() -> None:
    """Keep the newest reports only."""
    old = sorted(d for d in REPORTS.iterdir() if d.is_dir())[:-KEEP_REPORTS]
    for d in old:
        shutil.rmtree(d)


def summary(results: list[Result]) -> tuple[str, int]:
    """The last lines, and the exit code. A pending case is told but never decides."""
    failed = [r for r in results if r.state == "FAIL" and r.tier == "block"]
    passed = sum(r.state == "PASS" for r in results)
    pending = [r for r in results if r.state == "FAIL" and r.tier != "block"]
    ran = [r for r in results if r.state != "NOT RUN"]
    unrun = [f"{r.id} ({r.why})" for r in results if r.state == "NOT RUN"]
    unrun += [f"{r.id}: {s}" for r in results for s in r.skipped]
    lines = [f"NOT RUN  {x}" for x in unrun] + [f"PENDING  {r.id} failed: {r.why}" for r in pending]
    if failed:
        lines += [f"FAILED   {r.id}: {r.why}" for r in failed]
        return "\n".join(
            [*lines, f"RESULT: FAILED ({len(failed)} of {len(ran)}): " + "; ".join(r.id for r in failed)]
        ), 1
    if not ran:
        return "\n".join([*lines, "RESULT: NOTHING RAN"]), 1
    if unrun or pending:
        said = [f"{passed} checks passed"]
        said += [f"{len(pending)} failed that do not block yet"] if pending else []
        said += [f"{len(unrun)} not run"] if unrun else []
        return "\n".join([*lines, f"PARTLY CHECKED: {', '.join(said)} (listed above)"]), 0
    return f"ALL CHECKS PASSED ({passed})", 0


def lacks_nothing(results: list[Result], chosen: list[Case]) -> bool:
    """For --strict: every case ran, and no test in it was skipped but those the case file lists with a reason."""
    known = {c.id: c.may_skip for c in chosen}
    return all(r.state != "NOT RUN" and all(any(k in s for k in known[r.id]) for s in r.skipped) for r in results)


def show(result: Result, case: Case) -> None:
    counts = ", ".join(f"{n} {k}" for k, n in result.counts.items())
    print(f"{result.state:7} {result.seconds:6.1f} s  {case.what}" + (f" [{counts}]" if counts else ""), flush=True)
    if result.state != "PASS":
        print(f"                  {result.why}", flush=True)


def write_report(
    folder: Path, results: list[Result], args: argparse.Namespace, started: str, before: dict[str, str]
) -> None:
    commit, after = git("rev-parse", "HEAD").strip(), file_hashes()
    changed = sorted(p for p in before.keys() | after.keys() if before.get(p) != after.get(p))
    report = {
        "commit": commit or None,
        "tree": "dirty" if git("status", "--porcelain") else "clean",
        "complete": not (args.quick or args.only),
        "started": started,
        "ended": utc_now(),
        "machine": machine(),
        "versions": versions(),
        "failed": [r.id for r in results if r.state == "FAIL" and r.tier == "block"],
        "not_run": [r.id for r in results if r.state == "NOT RUN"],
        "changed_while_running": changed,
        "results": [asdict(r) for r in results],
        "files": before,
    }
    (folder / "report.json").write_text(json.dumps(report, indent=1) + "\n")
    if changed:
        print(f"Files changed while the checks ran, so this report stands for no commit: {', '.join(changed[:5])}")


def main() -> int:
    ap = argparse.ArgumentParser(
        prog="scripts/verify.sh", description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    ap.add_argument("--quick", action="store_true", help="only the quick cases: static checks and tests")
    ap.add_argument("--only", nargs="+", metavar="ID", help="only these cases")
    ap.add_argument("--list", action="store_true", help="list every case, also those for a person or an account")
    ap.add_argument(
        "--strict", action="store_true", help="exit 1 also when a chosen case or a test in it did not run, for CI"
    )
    a = ap.parse_args()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # so that a stopped check stops what it started
    every = cases()
    if a.list:
        for c in every:
            print(f"{c.id:20} {c.layer:8} {c.tier:8} {c.what}" + (f"  ({c.note})" if c.note else ""))
        return 0
    if unknown := set(a.only or []) - {c.id for c in every}:
        ap.error(f"no such case: {', '.join(sorted(unknown))}")
    chosen = [c for c in every if c.tier in ("block", "pending") and (not a.quick or c.speed == "quick")]
    if a.only:
        chosen = [c for c in every if c.id in a.only]
    folder = REPORTS / time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    folder.mkdir(parents=True)
    started, before = utc_now(), file_hashes()
    env = settings.for_child(PYTHONDONTWRITEBYTECODE="1")
    if shutil.which("relate") and not settings.find("LA_TEST_RELATE"):
        env["LA_TEST_RELATE"] = "1"  # the tests start a temporary Relate of their own
    commit = git("rev-parse", "HEAD").strip() or "none"
    print(f"Commit {commit}{' with local changes' if git('status', '--porcelain') else ''}, {started}")
    results: list[Result] = []
    for layer in dict.fromkeys(c.layer for c in chosen):
        print(f"\n{layer}")
        group = [c for c in chosen if c.layer == layer]
        for c in group:
            results.append(run_case(c, folder, env))
            show(results[-1], c)
        here = results[-len(group) :]
        states = ", ".join(f"{n} {s}" for s in ("PASS", "FAIL", "NOT RUN") if (n := sum(r.state == s for r in here)))
        print(f"  {layer}: {states} in {sum(r.seconds for r in here):.0f} s")
    if overlapping := [f"{c.id} with {', '.join(c.overlap)}" for c in chosen if c.overlap]:
        print(f"\nSome cases check the same things, so counts are not added up: {'; '.join(overlapping)}")
    write_report(folder, results, a, started, before)
    tidy()
    text, code = summary(results)
    print(f"Report: {folder.relative_to(ROOT)}/report.json, one log per case beside it\n{text}")
    return 1 if a.strict and not lacks_nothing(results, chosen) else code


if __name__ == "__main__":
    raise SystemExit(main())
