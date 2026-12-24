"""Publish the committed files to main and to the public site, check what is served, and be able to go back.

  python scripts/publish.py                 # check, show what changes, ask, push, wait for the site, compare, record
  python scripts/publish.py --check         # only compare the public site with the commit on main; changes nothing
  python scripts/publish.py --rollback      # put the commit before the last publication back (or: --rollback COMMIT)

Before anything is pushed: the tree is clean, a full scripts/verify.sh passed on exactly these files, and the site still
serves what main holds. The old commit is kept in runs/releases/ as a Git bundle. The push replaces main only if main is
still the commit that was shown (--force-with-lease). Afterwards every served file is read back and its SHA-256 compared
with the commit. The result goes to runs/releases/<time>.json and, as one line, to docs/releases.md; both are there
from the push on and are completed when the site has been compared. A rollback goes back one publication each time it
is called, and only to a commit that these records or main's own history hold.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lookagain.log import utc_now  # noqa: E402
from scripts import verify_report  # noqa: E402

SITE = "https://tony-workbench.github.io/look-again/"
BRANCH = "main"
SERVED = ("demo/", "index.html", "sitemap.xml")  # what the site is for; the rest of the repository is only source
VISIBLE = ("demo", "index.html", "README.md", "docs", "sitemap.xml", "video")
WAIT_S, POLL_S = 900.0, 10.0


class PublishError(RuntimeError):
    """Stopped; the message says what was and was not done."""


@dataclass(frozen=True)
class Place:
    root: Path
    remote: str
    site: str

    def git(self, *argv: str) -> str:
        r = subprocess.run(["git", "-C", str(self.root), *argv], capture_output=True, text=True)
        if r.returncode:
            raise PublishError(f"git {argv[0]} failed: {r.stderr.strip()[-300:]}")
        return r.stdout.strip()

    def on_main(self) -> str:
        """The commit main holds on the remote now."""
        found = self.git("ls-remote", self.remote, f"refs/heads/{BRANCH}").split()
        if not found:
            raise PublishError(f"{self.remote} has no {BRANCH}")
        return found[0]

    def have(self, commit: str) -> bool:
        r = subprocess.run(["git", "-C", str(self.root), "cat-file", "-e", f"{commit}^{{commit}}"], capture_output=True)
        return r.returncode == 0

    def is_in(self, commit: str, history_of: str) -> bool:
        argv = ["git", "-C", str(self.root), "merge-base", "--is-ancestor", commit, history_of]
        return subprocess.run(argv, capture_output=True).returncode == 0

    def releases(self) -> Path:
        folder = self.root / "runs" / "releases"
        folder.mkdir(parents=True, exist_ok=True)
        return folder


# --- the public site ------------------------------------------------------------------------------------


def served_files(place: Place, commit: str) -> dict[str, str]:
    """path -> SHA-256 of every file the site serves, taken from the commit."""
    out = {}
    for path in verify_report.commit_files(place.root, commit):
        if path.startswith(SERVED):
            blob = subprocess.run(
                ["git", "-C", str(place.root), "cat-file", "blob", f"{commit}:{path}"], capture_output=True, check=True
            ).stdout
            out[path] = hashlib.sha256(blob).hexdigest()
    return out


def ipv4_first() -> None:
    """On a network where IPv6 leads nowhere, each file would wait a minute before IPv4 is tried."""
    find = socket.getaddrinfo

    def sorted_find(
        host: str | None, port: str | int | None, family: int = 0, type: int = 0, proto: int = 0, flags: int = 0
    ) -> list:
        return sorted(find(host, port, family, type, proto, flags), key=lambda row: row[0] != socket.AF_INET)

    socket.getaddrinfo = sorted_find


def _live_sha(url: str) -> str:
    try:
        with urllib.request.urlopen(
            urllib.request.Request(url, headers={"Cache-Control": "no-cache"}), timeout=60
        ) as r:
            return hashlib.sha256(r.read()).hexdigest()
    except urllib.error.HTTPError as e:
        return f"status {e.code}"
    except OSError as e:
        return type(e).__name__


def compare_site(place: Place, commit: str) -> list[str]:
    """Every served file that is not the commit's, with what came instead."""
    want = served_files(place, commit)
    if not want:
        raise PublishError(f"commit {commit[:12]} has no file the site serves")
    urls = [f"{place.site}{quote(p)}?v={commit[:12]}" for p in want]  # the query keeps an old cached copy out
    with ThreadPoolExecutor(8) as pool:
        got = dict(zip(want, pool.map(_live_sha, urls)))
    return [f"{p}: {got[p] if len(got[p]) < 64 else 'other content'}" for p in want if got[p] != want[p]]


def wait_for_site(place: Place, commit: str, wait_s: float) -> list[str]:
    """Compare until everything matches or the time is up."""
    end = time.monotonic() + wait_s
    while (wrong := compare_site(place, commit)) and time.monotonic() < end:
        print(f"  {len(wrong)} files are not there yet", flush=True)
        time.sleep(POLL_S)
    return wrong


# --- records --------------------------------------------------------------------------------------------


def keep_old(place: Place, commit: str) -> Path:
    """A bundle of the commit that is about to be replaced; `git fetch <bundle>` brings it back into any clone."""
    ref = f"refs/releases/{commit[:12]}"
    place.git("update-ref", ref, commit)
    out = place.releases() / f"{commit[:12]}.bundle"
    place.git("bundle", "create", str(out), ref)
    place.git("bundle", "verify", str(out))
    return out


def _line(row: dict) -> str:
    """The row's line in docs/releases.md."""
    commits = (f"`{row['commit']}`", f"`{row['before']}`")
    return "| " + " | ".join((row["pushed"], row["what"], *commits, str(row["files_changed"]), row["site"])) + " |"


def record(place: Place, row: dict) -> Path:
    """Write the row down, or complete it: its file is named after the time of the push, and its line in
    docs/releases.md is put in the place of the one that is there."""
    out = place.releases() / f"{re.sub('[^0-9TZ]', '', row['pushed'])}.json"
    old = _line(json.loads(out.read_text())) if out.exists() else ""
    log = place.root / "docs" / "releases.md"
    if log.exists():
        lines = log.read_text().rstrip("\n").split("\n")
        if old and old in lines:
            lines[lines.index(old)] = _line(row)
        else:  # a new row goes under the last row of the table, whatever text stands around it
            rows = [n for n, line in enumerate(lines) if line.startswith("|")]
            lines.insert(rows[-1] + 1 if rows else len(lines), _line(row))
        log.write_text("\n".join(lines) + "\n")
    part = out.with_suffix(".part")
    part.write_text(json.dumps(row, indent=1) + "\n")
    part.replace(out)
    return out


def records(place: Place) -> list[dict]:
    """Every publication and rollback made from here, the oldest first."""
    return sorted((json.loads(f.read_text()) for f in place.releases().glob("*.json")), key=lambda r: r["pushed"])


def _last(line: list[str], commit: str) -> int:
    """Where a commit stands in the line; the last place, since one commit can be published twice."""
    return len(line) - 1 - line[::-1].index(commit)


def published_before(place: Place, now: str) -> str:
    """The commit that was public before `now` was published. A publication goes on top of what was there and a
    rollback takes away what is above its commit, so a second rollback goes further back, not forward again."""
    line: list[str] = []
    for r in records(place):
        if r["what"] == "rollback" and r["commit"] in line:
            line = line[: _last(line, r["commit"]) + 1]
        elif r["what"] == "rollback":
            line = [r["commit"]]
        else:
            line = [*(line if line[-1:] == [r["before"]] else [r["before"]]), r["commit"]]
    if now not in line:
        raise PublishError(f"no record here says how {now[:12]} came to {BRANCH}; name the commit: --rollback COMMIT")
    if _last(line, now) == 0:
        raise PublishError(f"nothing before {now[:12]} is recorded here; name the commit: --rollback COMMIT")
    return line[_last(line, now) - 1]


# --- the steps ------------------------------------------------------------------------------------------


def show_changes(place: Place, old: str, new: str) -> list[str]:
    files = [x for x in place.git("diff", "--name-status", "--no-renames", old, new, "--", *VISIBLE).splitlines() if x]
    every = [x for x in place.git("diff", "--name-only", old, new).splitlines() if x]
    print(f"{BRANCH} goes from {old} to {new}")
    print(f"{len(every)} files change, {len(files)} of them where visitors look:")
    for f in files[:60]:
        print("  " + f.replace("\t", "  "))
    if len(files) > 60:
        print(f"  and {len(files) - 60} more: git diff --stat {old[:12]} {new[:12]}")
    return every


def outside_the_pages(changed: list[str]) -> list[str]:
    """The areas with a change that the site does not serve: a top folder, or a file beside them."""
    return sorted({p.split("/")[0] for p in changed if not p.startswith(SERVED)})


def ask(word: str, commit: str) -> None:
    want = f"{word} {commit[:7]}"
    try:
        said = input(f"Type '{want}' to go on: ").strip()
    except EOFError:
        said = ""
    if said != want:
        raise PublishError("nothing was pushed")


def push(place: Place, old: str, new: str, what: str, checked_by: str) -> int:
    """Replace main, read it back, wait for the site, compare every file, and write it down."""
    changed = show_changes(place, old, new)
    if old == new:
        raise PublishError(f"{BRANCH} is already at this commit; use --check to look at the site")
    ask("publish" if what == "publication" else "rollback", new)
    began, bundle = time.monotonic(), keep_old(place, old)
    # the checks above are the ones hooks/pre-push makes, and a rollback has no fresh report
    place.git(
        "push",
        "--no-verify",
        f"--force-with-lease=refs/heads/{BRANCH}:{old}",
        place.remote,
        f"{new}:refs/heads/{BRANCH}",
    )
    row: dict = {"what": what, "commit": new, "before": old, "pushed": utc_now(), "checked_by": checked_by}
    row |= {"files_changed": len(changed), "site": "not compared yet", "url": place.site}
    row["changed_outside_the_pages"] = outside_the_pages(changed)
    out = record(place, row)  # now: whatever stops the wait, how to go back is written down
    if (there := place.on_main()) != new:
        record(place, row | {"site": f"not compared: {BRANCH} held {there[:12]} right after the push"})
        raise PublishError(f"pushed, but {BRANCH} now holds {there}; look at it before anything else")
    print(f"{BRANCH} is {new}, pushed {row['pushed']}. The old commit is kept in {bundle.relative_to(place.root)}")
    print("Waiting for the site")
    try:
        wrong = wait_for_site(place, new, WAIT_S)
    except KeyboardInterrupt:
        raise PublishError(
            f"stopped while waiting. {BRANCH} holds the new commit; compare the site with: "
            f"python scripts/publish.py --check --wait {WAIT_S:.0f}"
        ) from None
    files = served_files(place, new)
    row |= {"site_checked": utc_now(), "site": f"{len(files) - len(wrong)} of {len(files)} files match"}
    row["took_s"] = round(time.monotonic() - began, 1)  # from the typed yes until every file was compared
    record(place, row | {"wrong": wrong, "served": files})
    print(f"Outside the public pages: {', '.join(row['changed_outside_the_pages']) or 'nothing'}")
    print(f"The {what} took {row['took_s']:.0f} s")
    print(f"{row['site']}. Recorded in {out.relative_to(place.root)} and docs/releases.md")
    if wrong:
        print("\n".join(f"  {w}" for w in wrong[:20]))
        print("The site is not the published commit. Go back with: python scripts/publish.py --rollback")
        return 1
    return 0


def publish(place: Place, site_differs: bool) -> int:
    if dirty := place.git("status", "--porcelain"):
        raise PublishError(f"the tree has {len(dirty.splitlines())} uncommitted changes; nothing was pushed")
    new, old = place.git("rev-parse", "HEAD"), place.on_main()
    try:
        path, report = verify_report.covering(place.root, verify_report.commit_files(place.root, new), full=True)
    except LookupError as e:
        raise PublishError(f"this commit is not checked: {e}") from None
    print(f"Checked by {path.relative_to(place.root)}")
    for x in verify_report.left_out(report):
        print(f"  {x}")
    if not place.have(old):
        place.git("fetch", "--quiet", place.remote, f"refs/heads/{BRANCH}")
    if (drift := compare_site(place, old)) and not site_differs:
        raise PublishError(
            f"the site does not serve what {BRANCH} holds ({len(drift)} files, such as {drift[0]}). A deployment may still "
            "be going on. When you know why, use --site-differs. Nothing was pushed"
        )
    return push(place, old, new, "publication", str(path.relative_to(place.root)))


def bring_back(place: Place, commit: str) -> None:
    """Have the commit in this clone, from its bundle when it is gone."""
    bundle = place.releases() / f"{commit[:12]}.bundle"
    if not place.have(commit) and bundle.exists():
        place.git("fetch", "--quiet", str(bundle), f"refs/releases/{commit[:12]}:refs/releases/{commit[:12]}")
    if not place.have(commit):
        raise PublishError(f"{commit} is neither in this clone nor in {bundle.relative_to(place.root)}")


def was_public(place: Place, named: str, now: str) -> tuple[str, str]:
    """The full id of a named commit and where it is known from; refused when it was never on main."""
    recorded = {c for r in records(place) for c in (r["commit"], r["before"])}
    found = [c for c in recorded if len(named) >= 7 and c.startswith(named)]
    if len(found) == 1:
        return found[0], "a commit recorded as published"
    if place.have(named):
        full = place.git("rev-parse", f"{named}^{{commit}}")
        if full in recorded:
            return full, "a commit recorded as published"
        if place.is_in(full, now):
            return full, f"a commit in the history of {BRANCH}"
    raise PublishError(f"{named} was never on {BRANCH}: neither the records here nor its history hold it")


def rollback(place: Place, commit: str) -> int:
    old = place.on_main()
    if not place.have(old):
        place.git("fetch", "--quiet", place.remote, f"refs/heads/{BRANCH}")
    if commit:
        new, known = was_public(place, commit, old)
    else:
        new, known = published_before(place, old), "a commit recorded as published"
    bring_back(place, new)
    return push(place, old, new, "rollback", known)


def check(place: Place, commit: str, wait_s: float) -> int:
    commit = commit or place.on_main()
    if not place.have(commit):
        place.git("fetch", "--quiet", place.remote, commit)
    wrong, n = wait_for_site(place, commit, wait_s), len(served_files(place, commit))
    print(f"{utc_now()}  {place.site} against {commit}: {n - len(wrong)} of {n} files match")
    for w in wrong[:20]:
        print(f"  {w}")
    return 1 if wrong else 0


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    what = ap.add_mutually_exclusive_group()
    what.add_argument("--check", action="store_true", help="compare the site with main; read only")
    what.add_argument("--rollback", nargs="?", const="", metavar="COMMIT", help="put an earlier commit back")
    ap.add_argument("--commit", default="", help="with --check: compare with this commit instead of main")
    ap.add_argument("--wait", type=float, default=0.0, metavar="SECONDS", help="with --check: give a deployment time")
    ap.add_argument("--remote", default="origin")
    ap.add_argument("--site", default=SITE, help="the address the repository's root is served at")
    ap.add_argument("--site-differs", action="store_true", help="publish although the site does not match main now")
    a = ap.parse_args(argv)
    ipv4_first()
    place = Place(root, a.remote, a.site.rstrip("/") + "/")
    try:
        if a.check:
            return check(place, a.commit, a.wait)
        if a.rollback is not None:
            return rollback(place, a.rollback)
        return publish(place, a.site_differs)
    except PublishError as e:
        print(f"publish: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
