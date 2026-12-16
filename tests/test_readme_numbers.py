"""Every number the README and docs/results.md (the README's full tables) claim comes from a recorded
file: the scoreboard, the break-it results and the exam scores. Re-running and forgetting to update
them fails here."""
import hashlib
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FRONT = (ROOT / "README.md").read_text()
README = FRONT + "\n" + (ROOT / "docs" / "results.md").read_text()


def row(label: str, text: str | None = None) -> str:
    """The table row (in the README unless text is given) that starts with this label."""
    for line in (README if text is None else text).splitlines():
        if line.startswith("| ") and label in line.split("|")[1]:
            return line
    raise AssertionError(f"no README row for {label!r}")


def n(x) -> str:
    return f"{x:,}"


SCORE = json.loads((ROOT / "runs/scoreboard.json").read_text())


@pytest.mark.parametrize("run", SCORE["runs"], ids=lambda r: r["mode"])
def test_the_four_ways_table_matches_the_scoreboard(run):
    cells = [c.strip() for c in row(run["label"].replace(" (ours)", "")).split("|")[2:-1]]
    breaks, asked, redo, extra = cells
    assert re.match(rf"\**{run['red_total']}\**", breaks), breaks
    assert re.sub(r"\*", "", asked) == str(run["manager_lines"])
    m = run["model_redo"]
    assert redo.strip("*") == ("0" if not m["calls"] else f"{m['calls']} calls, {n(m['tokens'])} tokens")
    x = run["extra_vs_baseline"]
    # seconds are left out: the model's answer time through fal.ai varies by tens of seconds between runs
    want = f"+{x['distributor_calls']} supplier call{'s' if x['distributor_calls'] != 1 else ''}"
    assert extra.strip("*") == want


def test_the_crash_runs_all_ran_on_the_same_model():
    assert {r["model"] for r in SCORE["runs"] + SCORE["baselines"]} == {"gemini-4-hydrogen"}
    assert "Gemini (`gemini-4-hydrogen`)" in README


@pytest.mark.parametrize("run", [r["run"] for r in SCORE["runs"] + SCORE["baselines"]] + ["s0-l9", "s0-slow"])
def test_no_recorded_model_answer_came_from_the_stand_in(run):
    """A call that timed out or failed its check is answered by the stand-in; a run that says
    Gemini must not hide such answers."""
    spans = [json.loads(x) for x in (ROOT / "runs" / run / "trace.jsonl").read_text().splitlines() if x.startswith("{")]
    assert not [s for s in spans if s["kind"] == "model" and s.get("fallback")]


def _spans(run):
    return [json.loads(x) for x in (ROOT / "runs" / run / "trace.jsonl").read_text().splitlines() if x.startswith("{")]


def test_the_story_and_break_case_numbers_match_their_runs():
    kept = sum(1 for s in _spans("s0-look_again") if s["kind"] == "kept")
    assert f"The {kept} finished steps are replayed from history" in README
    b05 = json.loads((ROOT / "runs/break-05/result.json").read_text())
    tries = json.dumps(b05).count("refused_tries") and re.search(r'"refused_tries": (\d+)', json.dumps(b05)).group(1)
    assert f"Answer refused {tries} times" in README
    down = sum(1 for s in _spans("break-04") if s.get("reason") == "UNAVAILABLE")
    assert f"Waits out {down} refused calls" in README


def test_the_video_length_in_the_readme_matches_the_file():
    import shutil
    import subprocess
    video = ROOT / "video/look-again-recovery.mp4"
    if not shutil.which("ffprobe") or not video.exists():
        pytest.skip("needs ffprobe and the video")
    s = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                              str(video)], capture_output=True, text=True).stdout)
    minutes, seconds = divmod(round(s), 60)
    assert f"[Video ({minutes} min {seconds} s)]" in README


def test_the_break_it_line_matches_its_results():
    b = json.loads((ROOT / "runs/break_it.json").read_text())
    assert f"**{b['passed']} of {b['cases']} runs passed" in README
    assert b["duplicate_orders"] == 0 and b["unapproved_lines"] == 0
    kills = [k for r in b["runs"] if r["case"].startswith("random") for k in r["kills"]]
    assert ", ".join(f"`{k}`" for k in kills) in README


EXAMS = sorted((ROOT / "exams").glob("**/blind-*/scores-gemini-4-hydrogen.json"))   # blind and seen sets


@pytest.mark.parametrize("path", EXAMS, ids=lambda p: p.parent.name)
def test_the_exam_table_matches_the_scores(path):
    """Every set's row in exams/README.md, and the README's row for the set still blind, show its stored scores."""
    s = json.loads(path.read_text())
    lines = [row(path.parent.name, (ROOT / "exams" / "README.md").read_text())]
    if path.parent.parent.name != "seen":
        lines.append(row(path.parent.name))
    for line in lines:
        for k in ("ack", "facts", "invents", "red_ack", "red_card", "match_pick", "match_invents", "late_facts", "late_invents", "late_options"):
            if k in s and s[k]["of"]:
                assert f"{s[k]['right']}/{s[k]['of']}" in line, (k, line)


def test_the_upgrade_run_kept_the_old_instance_on_its_old_version():
    """runs/s0-upgrade: started on the old code, killed, resumed on the current code. Every boot of
    the parent instance took the old path; only the line-131 child, started after the upgrade, took the new one."""
    r = json.loads((ROOT / "runs/s0-upgrade/result.json").read_text())
    parent = r["instances"][0]
    v = [s for s in _spans("s0-upgrade") if s["kind"] == "version" and s["name"] == "retry-safe-reads"]
    mine = [s for s in v if s["instance"] == parent]
    assert r["status"] == "COMPLETED" and {s["code"] for s in mine} == {"old", "current"}
    assert not any(s["patched"] or s["crew_tasks"] for s in mine)
    child = [s for s in v if s["instance"] == f"{parent}-L131"]
    assert child and all(s["patched"] and s["crew_tasks"] and s["code"] == "current" for s in child)


def test_the_headline_number_is_the_break_it_result():
    b = json.loads((ROOT / "runs/break_it.json").read_text())
    assert b["duplicate_orders"] == 0 and b["passed"] == b["cases"]
    assert f"**0 orders sent twice in {b['passed']} of {b['cases']} crash runs**" in FRONT


def test_the_readme_stays_short():
    assert len(FRONT.splitlines()) <= 120


AGAIN = sorted((ROOT / "exams").glob("seen/blind-*/scores-gemini-4-hydrogen-after-fix.json"))


@pytest.mark.parametrize("path", AGAIN, ids=lambda p: p.parent.name)
def test_the_seen_sets_run_again_match_their_row(path):
    """A seen set run again after the fix: its row in exams/README.md shows the stored scores."""
    s = json.loads(path.read_text())
    line = row(f"again: {path.parent.name}", (ROOT / "exams" / "README.md").read_text())
    for k in ("ack", "facts", "invents", "red_ack", "red_card", "match_pick", "match_invents", "late_facts", "late_invents", "late_options"):
        if k in s and s[k]["of"]:
            assert f"{s[k]['right']}/{s[k]['of']}" in line, (k, line)


def test_three_seen_sets_were_run_again():
    assert [p.parent.name for p in AGAIN] == ["blind-13", "blind-14", "blind-15"]


def test_blind_16_ran_on_the_files_still_here_but_one():
    """docs/results.md names the one file changed since the set was frozen; a change to another needs a new set."""
    changed = [name for digest, name in (line.split() for line in (ROOT / "exams/blind-16/frozen.sha256").read_text().splitlines())
               if hashlib.sha256((ROOT / name).read_bytes()).hexdigest() != digest]
    assert changed == ["lookagain/activities.py"]
