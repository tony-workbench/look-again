"""scripts/verify.py: what it says when something fails, cannot run, or passes when it must not."""

import json
import subprocess
import sys
import time

import pytest

from scripts import verify
from scripts.verify import Case, Result


def case(id="x", run=("python", "-c", "pass"), **other):
    return Case(id=id, layer="unit", tier="block", what=id, run=list(run), **other)


@pytest.fixture
def go(tmp_path, monkeypatch):
    tools = verify.dev_tools()
    monkeypatch.setattr(verify, "ROOT", tmp_path)
    monkeypatch.setattr(verify, "dev_tools", lambda: tools)
    return lambda c: verify.run_case(c, tmp_path, {"PATH": "/usr/bin:/bin"})


def test_a_passing_case_keeps_its_log_and_counts(go, tmp_path):
    r = go(case(run=("python", "-c", "print('= 3 passed, 1 skipped in 0.1s =')")))
    assert (r.state, r.code, r.counts) == ("PASS", 0, {"passed": 3, "skipped": 1})
    assert "3 passed" in (tmp_path / r.log).read_text()


def test_a_failing_case_says_its_last_words(go):
    r = go(case(run=("python", "-c", "print('ok'); print('WRONG line 7'); print('bye'); raise SystemExit(3)")))
    assert r.state == "FAIL" and r.why == "exit code 3: WRONG line 7"


def test_a_control_that_passes_is_a_failure(go):
    assert go(case(fails=True)).why == "passed, but it must fail"
    assert go(case(run=("python", "-c", "raise SystemExit(1)"), fails=True)).state == "PASS"


def test_a_missing_program_is_not_run_with_the_reason(go):
    r = go(case(needs=["no-such-program"]))
    assert (r.state, r.why) == ("NOT RUN", "no-such-program is not installed")
    assert go(case(run=("no-such-program",))).state == "NOT RUN"


def test_a_slow_case_that_keeps_speaking_is_left_to_finish(go, monkeypatch):
    monkeypatch.setattr(verify, "QUIET_S", 8)
    # nothing is flushed here: that the lines arrive as they are printed is part of what is tested
    r = go(case(run=("python", "-c", "import time\nfor i in range(24): print('line', i); time.sleep(0.5)")))
    assert r.state == "PASS" and r.seconds > 8


def test_a_silent_case_is_stopped_with_all_it_started_and_its_log_stays(go, monkeypatch, tmp_path):
    monkeypatch.setattr(verify, "QUIET_S", 6)
    child = "import subprocess, sys, time; p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])"
    r = go(case(run=("python", "-c", f"{child}; print('child', p.pid); print('test_that_hangs'); time.sleep(600)")))
    assert (r.state, r.code) == ("FAIL", None)
    assert r.why == "no output for 0.1 min; the last line of its log: test_that_hangs"
    said = (tmp_path / r.log).read_text().splitlines()
    assert said[-1] == "test_that_hangs"
    for _ in range(600):
        state = subprocess.run(["ps", "-o", "stat=", "-p", said[0].split()[1]], capture_output=True, text=True).stdout
        if state.strip()[:1] in ("", "Z"):  # Z: ended, and nobody has collected it, as in a container without an init
            return
        time.sleep(0.1)
    raise AssertionError("what the case had started is still running")


def test_a_case_that_never_ends_is_stopped_at_the_last_limit(go, monkeypatch):
    monkeypatch.setattr(verify, "CAP_S", 3.6)
    r = go(case(run=("python", "-c", "import time\nwhile True: print('on and on'); time.sleep(0.2)")))
    assert r.state == "FAIL" and r.why == "over 0.001 h; the last line of its log: on and on"


def test_the_log_of_the_test_suite_ends_with_the_test_that_was_running(go, monkeypatch, tmp_path):
    (tmp_path / "test_one.py").write_text(
        "import time\ndef test_quick(): pass\ndef test_stands_still(): time.sleep(600)\n"
    )
    suite = next(c for c in verify.cases() if c.id == "tests").run
    monkeypatch.setattr(verify, "QUIET_S", 15)
    r = go(case(run=(*suite[:-1], "test_one.py")))
    assert r.state == "FAIL" and r.why.endswith("the last line of its log: test_one.py::test_stands_still"), r.why
    assert "test_one.py::test_quick PASSED" in (tmp_path / r.log).read_text()


def test_the_page_tests_start_the_browser_that_was_found(go, monkeypatch, tmp_path):
    shows = case(run=("python", "-c", "import os; print(os.environ['CHROME'])"), needs=["browser"])
    there = tmp_path / "chromium"
    monkeypatch.setattr(verify.browser, "find", lambda: str(there))
    assert go(shows).state == "NOT RUN" and "does not start" in go(shows).why
    there.write_text("#!/bin/sh\necho a library is missing >&2; exit 127\n")
    there.chmod(0o755)
    assert go(shows).state == "NOT RUN"
    there.write_text("#!/bin/sh\necho Chromium 1\n")
    r = go(shows)
    assert r.state == "PASS" and str(there) in (tmp_path / r.log).read_text()
    monkeypatch.setattr(verify.browser, "find", lambda: None)
    assert (go(shows).state, go(shows).why) == ("NOT RUN", "no Chromium found; set CHROME to one")


def result(id, state, tier="block", **other):
    return Result(id, "unit", tier, state, **other)


def test_the_last_line_claims_only_what_ran():
    assert verify.summary([result("a", "PASS")]) == ("ALL CHECKS PASSED (1)", 0)
    text, code = verify.summary([result("a", "PASS"), result("b", "NOT RUN", why="no node")])
    assert text.splitlines() == ["NOT RUN  b (no node)", "PARTLY CHECKED: 1 checks passed, 1 not run (listed above)"]
    assert code == 0
    text, code = verify.summary([result("a", "PASS", skipped=["1 skipped: needs ffprobe"])])
    assert text.startswith("NOT RUN  a: 1 skipped") and "PARTLY" in text
    text, code = verify.summary([result("a", "PASS"), result("b", "FAIL", why="exit code 1"), result("c", "FAIL")])
    assert text.splitlines()[-1] == "RESULT: FAILED (2 of 3): b; c" and code == 1
    assert verify.summary([result("a", "NOT RUN", why="x")])[1] == 1
    assert verify.summary([result("a", "PASS"), result("b", "FAIL", tier="pending")])[1] == 0


def test_the_case_file_is_sound():
    cases = verify.cases()
    ids = [c.id for c in cases]
    assert len(ids) == len(set(ids))
    for c in cases:
        assert c.tier in ("block", "pending", "later", "manual") and c.speed in ("quick", "full"), c.id
        assert set(c.overlap) <= set(ids), c.id
        assert c.note or c.tier == "block", f"{c.id} says no reason for not blocking"
    assert any(c.fails for c in cases), "no control shows that a check can fail"


def test_a_tool_is_used_only_at_its_pinned_version(monkeypatch, tmp_path):
    fake = tmp_path / "ruff"
    fake.write_text("#!/bin/sh\necho ruff 0.0.1\n")
    fake.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python"))
    monkeypatch.setattr(verify.shutil, "which", lambda n: str(fake) if n == "ruff" else None)
    assert verify.tool("ruff") is None
    fake.write_text(f"#!/bin/sh\necho ruff {verify.dev_tools()['ruff']}\n")
    assert verify.tool("ruff") == [str(fake)]


def test_a_pending_failure_is_told_and_not_counted_as_passed():
    text, code = verify.summary([result("a", "PASS"), result("b", "FAIL", tier="pending", why="exit code 1")])
    assert text.splitlines() == [
        "PENDING  b failed: exit code 1",
        "PARTLY CHECKED: 1 checks passed, 1 failed that do not block yet (listed above)",
    ]
    assert code == 0


def test_strict_takes_a_skipped_test_only_when_the_case_file_gives_the_reason():
    skipped = [result("a", "PASS", skipped=["1 skipped: needs a printer"])]
    assert not verify.lacks_nothing(skipped, [case("a")])
    assert verify.lacks_nothing(skipped, [case("a", may_skip={"a printer": "there is none in CI"})])
    assert not verify.lacks_nothing([result("a", "NOT RUN")], [case("a")])
    assert verify.lacks_nothing([result("a", "PASS")], [case("a")])


def test_results_made_by_other_code_are_named(tmp_path, monkeypatch, capsys):
    from scripts import verify_checks

    def git(*argv):
        subprocess.run(
            ["git", "-C", str(tmp_path), "-c", "user.name=T", "-c", "user.email=t@example.com", *argv], check=True
        )

    (tmp_path / "lookagain").mkdir()
    (tmp_path / "policy").mkdir()
    (tmp_path / "exams").mkdir()
    (tmp_path / "runs" / "s0-a").mkdir(parents=True)
    (tmp_path / "lookagain" / "a.py").write_text("x = 1")
    git("init", "-q")
    git("add", "lookagain")
    git("commit", "-qm", "one")
    here = subprocess.run(
        ["git", "-C", str(tmp_path), "rev-parse", "HEAD"], capture_output=True, text=True
    ).stdout.strip()
    said = {
        "scoreboard.json": {},
        "break_it.json": {"commit": here, "dirty": False},
        "local-faults.json": {"commit": here, "dirty": True},
        "local-live.json": {"commit": here},
        "response-times.json": {"commit": "0" * 40},
        "s0-a/result.json": {"commit": here},
    }
    for name, row in said.items():
        (tmp_path / "runs" / name).write_text(json.dumps(row))
    monkeypatch.setattr(verify_checks, "ROOT", tmp_path)
    monkeypatch.setattr(verify_checks, "RUNS", tmp_path / "runs")
    wrong = verify_checks.same_code()
    assert wrong == [f"runs/{x}.json was made by other code" for x in ("local-faults", "response-times")]
    assert "3 from this code, 2 from other code, 1 with no commit recorded" in capsys.readouterr().out


def test_a_hash_of_the_code_says_more_than_a_commit(tmp_path, monkeypatch):
    from scripts import code_id, verify_checks

    monkeypatch.setattr(verify_checks, "ROOT", tmp_path)
    (tmp_path / "lookagain").mkdir()
    (tmp_path / "policy").mkdir()
    (tmp_path / "lookagain" / "a.py").write_text("x = 1")
    row = {"commit": "0" * 40, "dirty": True, "code_sha256": code_id.code_sha256(tmp_path)}
    assert verify_checks._made_by(tmp_path / "runs" / "a.json", row) == "this code"
    (tmp_path / "lookagain" / "a.py").write_text("x = 2")
    assert verify_checks._made_by(tmp_path / "runs" / "a.json", row) == "other code"


def test_an_exam_set_counts_by_its_list_of_files(tmp_path, monkeypatch):
    from scripts import exam_set, verify_checks

    (tmp_path / "frozen.sha256").write_text("")
    for faults, state in (([], "this code"), (["changed since the set was started: a.py"], "other code")):
        monkeypatch.setattr(exam_set, "frozen_faults", lambda d, faults=faults: faults)
        assert verify_checks._made_by(tmp_path / "scores-m.json", {"commit": "0" * 40, "dirty": True}) == state
