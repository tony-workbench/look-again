"""The batches of runs (scripts/break_it.py, recovery_exam.py, judge_exam.py): their verdicts, what they
write down, and what they refuse. No run is started here."""

import json
import sys
import time
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import break_it
import exam_run
import judge_exam
import local_faults
import recovery_exam

from lookagain import harness
from lookagain.version import code_version

PASSED = {"status": "COMPLETED", "ok": True, "duplicate_orders": 0, "unapproved_lines": [], "seconds": 1, "crashes": 1}
PASSED |= {"lines_ordered": 161, "overspend_usd": 0, "silent_backorders": []}


@pytest.fixture
def runs(monkeypatch):
    """harness.run_one stood in for: each run ends as `ends[run]` says, PASS by default."""
    ends = {}

    def run_one(mode, run, **opt):
        end = ends.get(run)
        if isinstance(end, BaseException):
            raise end
        return {"status": "COMPLETED", "started": "2026-12-01T00:00:00.000Z", "ended": "2026-12-01T00:01:00.000Z"}

    monkeypatch.setattr(harness, "run_one", run_one)
    monkeypatch.setattr(break_it, "verify_case", lambda run, r, opt: PASSED | (ends.get(run) or {}))
    monkeypatch.setattr(break_it, "check", lambda run, r, opt: PASSED | (ends.get(run) or {}))
    return ends


CASES = [("break-00", "first", {}), ("break-01", "second", {}), ("break-02", "third", {})]


def test_a_service_that_does_not_answer_blocks_the_case_and_the_rest_is_not_run(runs):
    runs["break-01"] = httpx.ConnectError("refused")
    rows = break_it.run_all(CASES, resume=False)
    assert [r["verdict"] for r in rows] == ["PASS", "BLOCKED", "NOT RUN"]
    assert "scripts/stack.sh up" in rows[1]["failure"]
    s = break_it.summary(rows, 0.0)
    assert s["passed"] == 1 and s["verdicts"] == {"PASS": 1, "BLOCKED": 1, "NOT RUN": 1}


def test_a_batch_starts_no_case_once_its_model_calls_are_used_up(runs, monkeypatch):
    asked = [{"kind": k, "ts": 9e12} for k in ("model", "model_request", "model_request", "step")]
    monkeypatch.setattr(break_it.trace, "read", lambda run: asked)
    assert break_it.model_calls("any") == 2
    assert [r["verdict"] for r in break_it.run_all(CASES, False, max_calls=3)] == ["PASS", "PASS", "NOT RUN"]


def test_a_run_that_never_ends_fails_and_the_next_case_still_runs(runs):
    runs["break-00"] = TimeoutError("break-00 did not finish in 1s")
    runs["break-01"] = {"ok": False, "duplicate_orders": 1}
    rows = break_it.run_all(CASES, resume=False)
    assert [r["verdict"] for r in rows] == ["FAIL", "FAIL", "PASS"]
    assert break_it.summary(rows, 0.0)["duplicate_orders"] == 1


def test_a_summary_names_the_commit_the_machine_the_model_and_utc_times(runs):
    s = break_it.summary(break_it.run_all(CASES, resume=False), 0.0)
    assert (
        {k: s[k] for k in ("commit", "dirty")} == code_version()
        and s["schema_version"] >= 2
        and s["machine"]["cpu_count"]
    )
    assert all(s[k].endswith("Z") for k in ("started", "ended", "when")) and s["prompt"]["version"]


def test_a_named_case_keeps_its_number_whatever_the_number_of_random_ones():
    ten, none = break_it.cases(10, 7), break_it.cases(0, 7)
    n = len(break_it.NAMED)
    assert ten[:n] == none[:n] and ten[-1] == none[-1] == break_it.SLOW[0] and len(ten) == len(none) + 10
    recorded = json.loads((Path(__file__).resolve().parents[1] / "runs" / "break_it.json").read_text())["runs"]
    assert [name for name, _ in ten[: len(recorded)]] == [r["case"] for r in recorded]


def write_set(folder, cases):
    (folder / "cases.jsonl").write_text("".join(json.dumps(c) + "\n" for c in cases))
    return folder


def test_a_recovery_set_with_a_double_id_or_an_unknown_option_is_refused_before_any_run(tmp_path):
    ok = {"id": "r1", "name": "one", "opt": {"kills": ["read:5"]}}
    assert recovery_exam.load_cases(write_set(tmp_path, [ok])) == [ok]
    for bad in ([ok, ok], [{**ok, "opt": {"explode": 1}}], []):
        with pytest.raises(ValueError, match="cases"):
            recovery_exam.load_cases(write_set(tmp_path, bad))


def test_the_recorded_recovery_set_still_loads():
    assert len(recovery_exam.load_cases(Path(__file__).resolve().parents[1] / "exams" / "recovery-1")) == 40


def test_a_recovery_set_cut_by_a_missing_service_writes_no_result(runs, tmp_path, monkeypatch, capsys):
    cases = [{"id": f"x{i}", "name": "n", "opt": {}} for i in range(3)]
    runs["rec-x1"] = httpx.ConnectError("refused")
    monkeypatch.setattr(sys, "argv", ["recovery_exam", str(write_set(tmp_path, cases))])
    (break_it.config.RUNS / "rec-x0").mkdir(exist_ok=True)
    assert recovery_exam.main() == 2 and not (tmp_path / "results.json").exists()
    assert json.loads(capsys.readouterr().out)["verdicts"] == {"PASS": 1, "BLOCKED": 1, "NOT RUN": 1}


@pytest.mark.parametrize("script", [recovery_exam, judge_exam])
def test_results_that_exist_are_never_written_over(script, monkeypatch, tmp_path):
    (tmp_path / "results.json").write_text("{}")
    monkeypatch.setattr(judge_exam, "EXAMS", tmp_path.parent)
    argv = [str(tmp_path)] if script is recovery_exam else ["--out", tmp_path.name]
    monkeypatch.setattr(sys, "argv", ["x", *argv])
    with pytest.raises(SystemExit, match="results already"):
        script.main()


@pytest.mark.parametrize(
    ("argv", "blocked", "whole"), [([], False, True), ([], True, False), (["--random", "3"], False, False)]
)
def test_only_a_whole_batch_replaces_the_committed_result(runs, tmp_path, monkeypatch, capsys, argv, blocked, whole):
    monkeypatch.setattr(break_it.config, "RUNS", tmp_path)
    monkeypatch.setattr(sys, "argv", ["break_it", *argv])
    (tmp_path / "break_it.json").write_text("the committed one")
    if blocked:
        runs["break-05"] = httpx.ConnectError("refused")
    break_it.main()
    assert ((tmp_path / "break_it.json").read_text() != "the committed one") == whole
    assert (tmp_path / "break_it.partial.json").exists() != whole


@pytest.fixture
def blind(runs, tmp_path, monkeypatch):
    """A set of three cases; `go(*argv)` runs the exam and `made` holds the runs that were started."""
    monkeypatch.setattr(break_it.config, "RUNS", tmp_path / "runs")
    d = write_set(tmp_path, [{"id": f"y{i}", "name": "n", "opt": {}} for i in range(3)])
    made, real = [], harness.run_one

    def run_one(mode, run, **opt):
        made.append(run)
        return real(mode, run, **opt)

    monkeypatch.setattr(harness, "run_one", run_one)

    def go(*argv):
        made.clear()
        monkeypatch.setattr(sys, "argv", ["recovery_exam", str(d), *argv])
        return recovery_exam.main()

    go.made, go.results = made, d / "results.json"
    return go


def test_a_case_that_ran_out_of_time_is_not_run_again(runs, blind, monkeypatch):
    monkeypatch.setattr(recovery_exam.trace, "read", lambda run: [{"kind": "relate", "ts": 9e12}])
    runs |= {"rec-y0": TimeoutError("too slow"), "rec-y1": SystemExit("cut")}
    with pytest.raises(SystemExit, match="cut"):
        blind()
    runs.clear()
    assert blind("--resume") == 1 and blind.made == ["rec-y2"]
    rows = json.loads(blind.results.read_text())["rows"]
    assert [(r["verdict"], r["nothing_twice"]) for r in rows[:2]] == [("FAIL", False)] * 2
    assert "too slow" in rows[0]["failure"] and "run once" in rows[1]["failure"] and rows[2]["verdict"] == "PASS"


def test_a_set_that_was_started_goes_on_only_with_resume(runs, blind):
    runs["rec-y1"] = httpx.ConnectError("refused")
    assert blind() == 2
    with pytest.raises(SystemExit, match="--resume"):
        blind()
    assert blind.made == []


@pytest.mark.parametrize("began", [False, True])
def test_a_blocked_case_keeps_its_run_only_if_nothing_of_it_happened(runs, blind, monkeypatch, began):
    runs["rec-y0"] = httpx.ConnectError("refused")
    seen = [{"kind": "run", "ts": 9e12}, *([{"kind": "relate", "ts": 9e12}] if began else [])]
    monkeypatch.setattr(recovery_exam.trace, "read", lambda run: seen if run == "rec-y0" else [])
    blind()
    runs.clear()
    if blind.results.exists():
        rows = json.loads(blind.results.read_text())["rows"]
        assert began and rows[0]["verdict"] == "FAIL" and "blocked after it began" in rows[0]["failure"]
    else:
        assert not began and blind("--resume") == 0 and blind.made[0] == "rec-y0"


@pytest.fixture
def faults(tmp_path, monkeypatch):
    """local_faults over three cases; `ends[number]` is the verdict of the next run of that case."""
    ends, made = {}, []

    def one(number, name, opt, earlier):
        made.append((number, earlier))
        return {"number": number, "case": name, "verdict": ends.get(number, "PASS")}

    monkeypatch.setattr(local_faults, "one", one)
    monkeypatch.setattr(break_it, "cases", lambda *a: [(f"case {i}", {}) for i in range(3)])
    out = tmp_path / "faults.json"

    def go(*argv):
        made.clear()
        monkeypatch.setattr(sys, "argv", ["local_faults", "--out", str(out), *argv])
        code = local_faults.main()
        part = out.with_suffix(".partial.json")
        return code, json.loads((part if part.exists() else out).read_text())

    go.ends, go.made, go.out = ends, made, out
    return go


def test_a_failed_case_stays_until_it_is_made_again(faults):
    faults.ends[1] = "FAIL"
    code, _ = faults()
    assert code == 1
    code, got = faults("--only", "2")
    assert code == 1 and [r["verdict"] for r in got["runs"]] == ["PASS", "FAIL", "PASS"] and faults.made == []
    faults.ends.clear()
    code, got = faults("--only", "1")
    assert code == 0 and got["passed"] == 3 and faults.made == [(1, 1)]
    assert [r["verdict"] for r in got["earlier_attempts"]] == ["FAIL"]


def test_repeats_of_a_fault_case_are_all_kept_beside_its_own_result(faults):
    faults.ends[1] = "FAIL"
    code, got = faults("--only", "1", "--repeat", "2")
    assert code == 1 and [r["verdict"] for r in got["repeats"]] == ["FAIL", "FAIL"] and got["runs"] == []
    faults.ends.clear()
    assert faults("--only", "1", "--repeat", "1")[0] == 1  # the two that failed still count
    code, got = faults()
    assert code == 0 and got["passed"] == 3 and len(got["repeats"]) == 3 and got["earlier_attempts"] == []
    assert faults.made[1] == (1, 3)  # a run name of its own


def test_some_of_the_fault_cases_do_not_replace_a_whole_result(faults, monkeypatch):
    faults.out.write_text("{}")
    assert len(faults("--only", "0")[1]["runs"]) == 1 and faults.out.read_text() == "{}"
    faults.ends[1] = "BLOCKED"
    faults()
    assert faults.out.read_text() == "{}"
    faults.ends.clear()
    faults()
    assert json.loads(faults.out.read_text())["passed"] == 3
    assert not faults.out.with_suffix(".partial.json").exists()
    monkeypatch.setattr(local_faults, "code_sha256", lambda: "other code")
    faults("--only", "0")
    assert json.loads(faults.out.read_text())["cases"] == 3


def test_a_case_cut_before_its_workflow_began_still_has_its_run(runs, blind, monkeypatch):
    monkeypatch.setattr(recovery_exam.trace, "read", lambda run: [{"kind": "run", "ts": 9e12}])
    runs["rec-y0"] = SystemExit("cut while the services were asked")
    with pytest.raises(SystemExit, match="cut"):
        blind()
    runs.clear()
    assert blind("--resume") == 0 and blind.made == ["rec-y0", "rec-y1", "rec-y2"]


def test_what_an_older_run_of_that_name_left_does_not_use_the_case_up(runs, blind, monkeypatch):
    monkeypatch.setattr(recovery_exam.trace, "read", lambda run: [{"kind": "relate", "ts": 5.0}])
    runs["rec-y0"] = SystemExit("cut")
    with pytest.raises(SystemExit):
        blind()
    runs.clear()
    assert blind("--resume") == 0 and blind.made[0] == "rec-y0"


def test_two_recovery_exams_of_one_set_do_not_run_at_once(runs, blind, monkeypatch):
    folder = recovery_exam.begun_folder(blind.results.parent)
    folder.mkdir(parents=True)
    with exam_run.alone(folder), pytest.raises(SystemExit, match="another run"):
        blind()
    assert blind.made == [] and blind() == 0


def requests_at(monkeypatch, calls):
    """Each run has made two model calls, at the time it was made last."""
    monkeypatch.setattr(
        break_it.trace, "read", lambda run: [{"kind": "model_request", "ts": calls[run]}] * 2 if run in calls else []
    )


def test_the_cap_on_calls_counts_this_calls_cases_only(runs, blind, monkeypatch):
    calls, real = {}, harness.run_one

    def run_one(mode, run, **opt):
        calls[run] = time.time()
        return real(mode, run, **opt)

    monkeypatch.setattr(harness, "run_one", run_one)
    requests_at(monkeypatch, calls)
    for n in range(3):  # each call has room for one more case
        assert blind(*(["--resume"] if n else []), "--max-calls", "2") == (0 if n == 2 else 2)
        assert blind.made == [f"rec-y{n}"]


def test_a_recovery_set_done_in_two_sessions_names_both(runs, blind):
    runs["rec-y1"] = httpx.ConnectError("refused")
    assert blind() == 2
    first = time.time()
    runs.clear()
    assert blind("--resume") == 0
    got = json.loads(blind.results.read_text())
    assert len(got["sessions"]) == 2 and got["started"] == got["sessions"][0]["started"] <= exam_run.utc_now(first)
    assert got["ended"] == got["sessions"][1]["ended"] >= got["sessions"][1]["started"]
    assert all(s["machine"]["cpu_count"] and s["commit"] for s in got["sessions"])


@pytest.mark.parametrize(("lines", "asked", "want"), [(161, 0, True), (160, 1, True), (160, 0, False)])
def test_a_recovery_run_is_finished_when_every_line_is_ordered_or_with_the_manager(lines, asked, want):
    row = PASSED | {"lines_ordered": lines, "lines_with_manager": asked}
    assert recovery_exam.ITEMS["finished"](row) is want


def test_a_line_the_manager_has_is_counted_apart_from_the_ordered_ones(monkeypatch):
    clean = {"duplicate_orders": 0, "unapproved_lines": [], "silent_backorders": [], "overspend_usd": 0}
    told = {"ok": True, "model_batches_redone": [], "model_batches_cut_by_kill": []}
    monkeypatch.setattr(break_it.score, "score_run", lambda run: {"red": clean})
    monkeypatch.setattr(break_it.replay, "check", lambda run, **k: told)
    monkeypatch.setattr(break_it.trace, "read", lambda run: [])
    first, *rest = break_it.LINES
    r = {"status": "COMPLETED", "seconds": 1, "events": [], "orders": [{"line": n} for n in rest], "output": {}}
    for asked, want in (([first, rest[0]], True), ([rest[0]], False)):  # a line that is both counts as ordered
        got = break_it.check("r", r | {"output": {"asked_lines": asked}})
        assert (got["lines_ordered"], got["lines_with_manager"]) == (160, int(want))
        assert recovery_exam.ITEMS["finished"](got) is want and got["ok"] is want


def test_a_kept_case_costs_a_batch_nothing(runs, monkeypatch):
    requests_at(monkeypatch, {"break-00": 5.0, "break-01": 5.0, "break-02": 9e12})
    assert [r["verdict"] for r in break_it.run_all(CASES, True, max_calls=2)] == ["PASS"] * 3


@pytest.fixture
def day(monkeypatch):
    """A real model is named, and `day(left)` leaves that many tokens for today."""
    monkeypatch.setattr(break_it.model, "real", lambda: True)
    monkeypatch.setattr(break_it.budget, "MAX_TOKENS_PER_DAY", 3_000_000)
    return lambda left: monkeypatch.setattr(break_it.budget, "used_today", lambda: 3_000_000 - left)


def test_a_batch_that_todays_tokens_cannot_carry_does_not_start(runs, blind, day, tmp_path, monkeypatch):
    each = break_it.budget.TOKENS_A_RUN
    day(3 * each - 1)
    with pytest.raises(SystemExit, match="3 runs need about"):
        blind()
    assert blind.made == [] and not any(recovery_exam.begun_folder(blind.results.parent).glob("*"))
    day(3 * each)
    assert blind() == 0
    monkeypatch.setattr(sys, "argv", ["break_it", "--only", "0", "1"])
    day(2 * each - 1)
    blind.made.clear()
    with pytest.raises(SystemExit, match="LA_MAX_TOKENS_PER_DAY"):
        break_it.main()
    assert blind.made == []


def test_only_the_cases_still_to_run_need_room(runs, blind, day):
    day(10**6)
    runs["rec-y2"] = httpx.ConnectError("refused")
    assert blind() == 2
    runs.clear()
    day(break_it.budget.TOKENS_A_RUN)
    assert blind("--resume") == 0


def test_the_stand_in_needs_no_room(runs, blind, day, monkeypatch):
    day(0)
    monkeypatch.setattr(break_it.model, "real", lambda: False)
    assert blind() == 0


@pytest.mark.parametrize("script", [break_it, judge_exam, local_faults])
def test_two_batches_of_one_kind_do_not_run_at_once(script, tmp_path, monkeypatch):
    """They use the same run folders, so the second would delete the first one's runs."""
    monkeypatch.setattr(break_it.config, "RUNS", tmp_path)
    monkeypatch.setattr(sys, "argv", ["x", *([] if script is break_it else ["--out", "new"])])
    monkeypatch.setattr(script, "_batch", lambda *a: pytest.fail("two at once"), raising=False)
    monkeypatch.setattr(harness, "run_one", lambda *a, **k: pytest.fail("two at once"))
    monkeypatch.setattr(judge_exam, "_finished", lambda run: True)
    with exam_run.batch(script.__name__), pytest.raises(SystemExit, match="another"):
        script.main()


CARD = [{"kind": "model", "name": "ask_card", "line": 150}, {"kind": "relate", "name": "ask_create", "line": 150}]


@pytest.mark.parametrize(("rise", "owed"), [(2, False), (5, False), (5.1, True), (8, True)])
def test_a_card_is_owed_only_for_a_rise_past_the_lines_variance(rise, owed):
    """Line 150 is approved with 5 %: a smaller rise may be ordered, so nobody has to be asked."""
    trace = [{"kind": "relate", "name": "save_receipts", "receipts": [{"line": 150, "ppv": 0.05}]}]
    answer = {"manager": [{"event": "ack_review_150"}]}
    none, one = {"written": 0, "asks": 0, "answered": 0}, {"written": 1, "asks": 1, "answered": 1}
    opt = {"ack_up": {150: rise}}
    assert break_it._cards({"manager": []}, opt, trace) == ({"150": none} if owed else {})
    assert break_it._cards(answer, opt, trace + CARD) == ({"150": one} if owed else {})
