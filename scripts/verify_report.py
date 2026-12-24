"""Does a report of scripts/verify.sh stand for these files? Used by scripts/publish.py and the Git hooks.

python scripts/verify_report.py HEAD      # a full, unfailed report with exactly this commit's files
python scripts/verify_report.py --staged  # an unfailed report with the staged files as they are staged
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def git(root: Path, *argv: str) -> str:
    return subprocess.run(["git", "-C", str(root), *argv], capture_output=True, text=True, check=True).stdout


def commit_files(root: Path, commit: str) -> dict[str, str]:
    """path -> blob id of every file in a commit."""
    out = {}
    for line in git(root, "ls-tree", "-r", "-z", "--full-tree", commit).split("\0"):
        if line:
            about, path = line.split("\t", 1)
            out[path] = about.split()[2]
    return out


def staged_files(root: Path) -> dict[str, str]:
    """path -> blob id of what the next commit changes; a deleted file has the id ''."""
    out = {}
    fields = git(root, "diff", "--cached", "--raw", "--no-renames", "--abbrev=40", "-z").split("\0")
    for about, path in zip(fields[::2], fields[1::2]):
        _, _, _, new, state = about.split()
        out[path] = "" if state == "D" else new
    return out


def reports(root: Path) -> list[tuple[Path, dict]]:
    """Every report, the newest first."""
    found = sorted((root / "runs" / "verify").glob("*/report.json"), reverse=True)
    return [(p, json.loads(p.read_text())) for p in found]


def unfit(report: dict, full: bool) -> str:
    if report["failed"]:
        return f"failed: {', '.join(report['failed'])}"
    if report["changed_while_running"]:
        return "files changed while it ran"
    if full and not report["complete"]:
        return "it ran only some of the checks"
    return ""


def left_out(report: dict) -> list[str]:
    """What a passing report leaves open: the checks that could not run, those that failed but do not block
    yet, and the tests skipped inside the others."""
    results = report.get("results", [])
    failed = [r for r in results if r.get("state") == "FAIL" and r.get("tier") != "block"]
    return [
        *(f"not run: {x}" for x in report["not_run"]),
        *(f"failed, does not block: {r['id']}" + (f" ({r['why']})" if r.get("why") else "") for r in failed),
        *(f"not run: {r['id']}: {s}" for r in results for s in r.get("skipped", [])),
    ]


def covering(root: Path, files: dict[str, str], full: bool) -> tuple[Path, dict]:
    """The newest report that checked exactly these contents. Raises LookupError with the reason when there is none."""
    why = "no report in runs/verify/"
    for path, report in reports(root):
        checked = report["files"]
        differs = sorted(p for p, blob in files.items() if checked.get(p, "") != blob)
        if full:  # a file that was there during the checks but is not in the commit may be what made them pass
            differs += sorted(checked.keys() - files.keys())
        reason = unfit(report, full) or (f"{len(differs)} files differ, such as {differs[0]}" if differs else "")
        if not reason:
            return path, report
        if why.startswith("no report"):
            why = f"the newest report ({path.parent.name}): {reason}"
    raise LookupError(f"{why}. Run scripts/verify.sh{'' if full else ' --quick'} first")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("commit", nargs="?", default="HEAD")
    ap.add_argument("--staged", action="store_true")
    a = ap.parse_args()
    files = staged_files(ROOT) if a.staged else commit_files(ROOT, a.commit)
    try:
        path, report = covering(ROOT, files, full=not a.staged)
    except LookupError as e:
        print(f"Not checked: {e}", file=sys.stderr)
        return 1
    print(f"Checked by {path.relative_to(ROOT)}")
    for x in left_out(report):
        print(f"  {x}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
