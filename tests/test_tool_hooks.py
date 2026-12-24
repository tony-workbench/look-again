"""The two Git hooks in hooks/, run by Git itself in a throwaway repository."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts import verify_report

ROOT = Path(__file__).resolve().parents[1]
WHO = {
    "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "t@example.com",
}  # fmt: skip


def git(root, *argv):
    return subprocess.run(["git", "-C", str(root), *argv], capture_output=True, text=True, env=os.environ | WHO)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "clone"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / "scripts" / "verify_report.py", root / "scripts")
    shutil.copytree(ROOT / "hooks", root / "hooks")
    (root / ".gitignore").write_text("runs/\n__pycache__/\n")
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "core.hooksPath", "hooks")
    git(root, "add", "-A")
    return root


def checked(root, complete=True, failed=()):
    """What scripts/verify.py writes for the files as they are staged now."""
    listed = git(root, "ls-files", "-s").stdout.splitlines()
    files = {line.split("\t")[1]: line.split()[1] for line in listed}
    out = root / "runs" / "verify" / "20260101T000000Z"
    out.mkdir(parents=True, exist_ok=True)
    row = {"failed": list(failed), "not_run": [], "complete": complete, "changed_while_running": [], "files": files}
    (out / "report.json").write_text(json.dumps(row))


def test_a_commit_needs_a_check_of_its_files(repo):
    r = git(repo, "commit", "-m", "feat: add the first files")
    assert r.returncode and "Run scripts/verify.sh --quick first" in r.stderr
    checked(repo, complete=False)
    assert git(repo, "commit", "-m", "feat: add the first files").returncode == 0


def test_a_file_staged_after_the_check_stops_the_commit(repo):
    checked(repo)
    (repo / "late.txt").write_text("x")
    git(repo, "add", "late.txt")
    r = git(repo, "commit", "-m", "feat: add the first files")
    assert r.returncode and "late.txt" in r.stderr


def test_a_failed_check_stops_the_commit(repo):
    checked(repo, failed=["tests"])
    r = git(repo, "commit", "-m", "feat: add the first files")
    assert r.returncode and "failed: tests" in r.stderr


CASE = "\n\nBug-Case: C15"


@pytest.mark.parametrize(
    "message, why",
    [
        ("fix", "<type>(<scope>)"),
        ("Add the first files", "<type>(<scope>)"),
        ("feature: add the first files", "<type>(<scope>)"),
        ("docs: typo", "what the change does"),
        ("docs: " + "x" * 64, "fewer than 70"),
        ("fix: keep the card after a reload" + CASE, "names the part"),
        ("fix(inbox): keep the card after a reload", "Bug-Case"),
        ("fix(inbox): keep the card after a reload\n\nBug-Case:", "Bug-Case"),
        ("fix(inbox): keep the card after a reload" + CASE + "\nBug-Case: C14", "exactly one"),
        ("fix(inbox): keep the card after a reload" + CASE + "\nQA-Pending: Safari", "Independent-Review"),
        ("docs: say it twice here\n\nIndependent-Review: a\nIndependent-Review: b", "once"),
    ],
)
def test_a_message_in_another_form_stops_the_commit(repo, message, why):
    checked(repo)
    r = git(repo, "commit", "-m", message)
    assert r.returncode and why in r.stderr and "Commit messages" in r.stderr


@pytest.mark.parametrize(
    "message",
    [
        "docs: " + "x" * 63,
        "ci(site): compare the site once a day",
        "fix(inbox): keep the card after a reload" + CASE,
        "fix(inbox): keep the card" + CASE + "\nQA-Pending: Safari on a phone\nIndependent-Review: pending",
        "Merge branch 'topic'",
        'Revert "feat: add the first files"',
        "fixup! feat: add the first files",
    ],
)
def test_a_message_in_the_right_form_passes(repo, message):
    checked(repo)
    r = git(repo, "commit", "-m", message)
    assert r.returncode == 0, r.stderr


def test_a_fix_of_tests_alone_says_so(repo):
    checked(repo)
    assert git(repo, "commit", "-m", "feat: add the first files").returncode == 0
    (repo / "tests").mkdir()
    (repo / "tests" / "test_x.py").write_text("x = 1\n")
    git(repo, "add", "-A")
    checked(repo)
    r = git(repo, "commit", "-m", "fix(inbox): wait for the card" + CASE)
    assert r.returncode and "test only" in r.stderr
    assert git(repo, "commit", "-m", "fix(inbox): test only, wait for the card" + CASE).returncode == 0


def test_main_takes_only_a_fully_checked_commit(repo, tmp_path):
    subprocess.run(["git", "init", "-q", "--bare", str(tmp_path / "remote.git")], check=True)
    git(repo, "remote", "add", "origin", str(tmp_path / "remote.git"))
    checked(repo, complete=False)
    assert git(repo, "commit", "-m", "feat: add the first files").returncode == 0
    assert git(repo, "push", "origin", "HEAD:refs/heads/try").returncode == 0
    r = git(repo, "push", "origin", "HEAD:refs/heads/main")
    assert r.returncode and "only some of the checks" in r.stderr
    checked(repo)
    assert git(repo, "push", "origin", "HEAD:refs/heads/main").returncode == 0


def test_a_deleted_file_counts_as_a_change(repo):
    checked(repo)
    git(repo, "commit", "-m", "feat: add the first files")
    git(repo, "rm", "-q", "--cached", ".gitignore")
    assert verify_report.staged_files(repo) == {".gitignore": ""}
    with pytest.raises(LookupError):
        verify_report.covering(repo, {".gitignore": ""}, full=False)


def test_the_diff_below_the_scissors_line_is_not_read_as_the_message(repo):
    checked(repo)
    message = "fix(inbox): keep the card after a reload" + CASE + "\n"
    editor = {"GIT_EDITOR": 'sh -c \'cat message - "$0" < /dev/null > whole; cat whole > "$0"\''}
    (repo / "message").write_text(message)
    r = subprocess.run(
        ["git", "-C", str(repo), "commit", "-v"], capture_output=True, text=True, env=os.environ | WHO | editor
    )
    assert r.returncode == 0, r.stderr
