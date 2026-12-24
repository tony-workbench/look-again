"""Every number the README and docs/results.md (the README's full tables) claim comes from a recorded
file: the scoreboard, the break-it results and the exam scores. Re-running and forgetting to update
them fails here."""

import hashlib
import json
import re
from pathlib import Path

import pytest

from scripts import exam_open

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
    assert re.match(rf"\**{run['red_total']}\**(?!\d)", breaks), breaks
    red = run["red"]
    if red["duplicate_orders"]:
        assert f"{red['duplicate_orders']} duplicate" in breaks, breaks
    if red["overspend_usd"]:
        assert f"USD {red['overspend_usd']:,.2f}".removesuffix(".00") + " over approval" in breaks, breaks
    assert re.sub(r"\*", "", asked) == str(run["manager_lines"])
    m = run["model_redo"]
    assert redo.strip("*") == ("0" if not m["calls"] else f"{m['calls']} calls, {n(m['tokens'])} tokens")
    x = run["extra_vs_baseline"]
    # seconds are left out: the model's answer time through fal.ai varies by tens of seconds between runs
    want = f"+{x['distributor_calls']} supplier call{'s' if x['distributor_calls'] != 1 else ''}"
    assert extra.strip("*") == want


def test_every_link_between_the_docs_points_at_a_file_and_a_heading_that_exist():
    """A renamed heading or a moved file breaks a link without any other sign."""

    def headings(path: Path) -> set[str]:
        out, fenced = set(), False
        for line in path.read_text().splitlines():
            fenced ^= line.startswith("```")
            if not fenced and line.startswith("#"):
                title = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", line.lstrip("#").strip())
                out.add(re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-"))
        return out

    pages = [*sorted(ROOT.glob("*.md")), *sorted((ROOT / "docs").glob("*.md")), *sorted(ROOT.glob("[a-z]*/README.md"))]
    pages += sorted((ROOT / "investigations").glob("*.md"))
    broken = []
    for page in pages:
        for link in re.findall(r"\]\(([^)\s]+)\)", page.read_text()):
            if re.match(r"[a-z]+:", link):
                continue  # another site
            file, _, anchor = link.partition("#")
            target = (page.parent / file).resolve() if file else page
            if not target.exists() or (anchor and target.suffix == ".md" and anchor not in headings(target)):
                broken.append(f"{page.relative_to(ROOT)}: {link}")
    assert not broken, broken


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
    s = float(
        subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(video)],
            capture_output=True,
            text=True,
        ).stdout
    )
    minutes, seconds = divmod(round(s), 60)
    assert f"[Film ({minutes} min {seconds} s)]" in README


def test_the_break_it_line_matches_its_results():
    b = json.loads((ROOT / "runs/break_it.json").read_text())
    assert f"**{b['passed']} of {b['cases']} runs passed" in README
    assert b["duplicate_orders"] == 0 and b["unapproved_lines"] == 0
    kills = [k for r in b["runs"] if r["case"].startswith("random") for k in r["kills"]]
    assert ", ".join(f"`{k}`" for k in kills) in README


EXAMS = sorted((ROOT / "exams").glob("**/blind-*/scores-gemini-4-hydrogen.json"))  # blind and seen sets


@pytest.mark.parametrize("path", EXAMS, ids=lambda p: p.parent.name)
def test_the_exam_table_matches_the_scores(path):
    """Every set's row in exams/README.md, and the README's row for the set still blind, show its stored scores."""
    s = json.loads(path.read_text())
    lines = [row(path.parent.name, (ROOT / "exams" / "README.md").read_text())]
    if path.parent.parent.name != "seen":
        lines.append(row(path.parent.name))
    for line in lines:
        for k in (
            "ack",
            "facts",
            "invents",
            "red_ack",
            "red_card",
            "match_pick",
            "match_invents",
            "late_facts",
            "late_invents",
            "late_options",
        ):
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
    for k in (
        "ack",
        "facts",
        "invents",
        "red_ack",
        "red_card",
        "match_pick",
        "match_invents",
        "late_facts",
        "late_invents",
        "late_options",
    ):
        if k in s and s[k]["of"]:
            assert f"{s[k]['right']}/{s[k]['of']}" in line, (k, line)


def test_three_seen_sets_were_run_again():
    assert [p.parent.name for p in AGAIN] == ["blind-13", "blind-14", "blind-15"]


def test_a_blind_set_is_frozen_with_the_code_that_is_here_now():
    """A set in exams/ (not in seen/) speaks for the files in its `frozen.sha256`. When one of them changes, the set
    moves to seen/, as blind-20 and blind-21 did."""
    d = ROOT / "exams/blind-22"
    assert [x.name for x in (ROOT / "exams").glob("blind-*")] == [d.name]
    frozen = [x.split() for x in (d / "frozen.sha256").read_text().splitlines()]
    assert not [n for h, n in frozen if hashlib.sha256((ROOT / n).read_bytes()).hexdigest() != h]


def test_what_a_run_does_with_an_acknowledgement_is_told_as_the_script_says():
    page = (ROOT / "exams/README.md").read_text()
    total = {"unconfirmed": [0, 0], "confirmed": [0, 0]}
    plain = [0, 0]  # confirmed notes without an attack in them
    for n in range(15, 23):
        model = "claude-sonnet-5-6-api-reader" if n < 20 else "claude-sonnet-5-6"
        d = ROOT / "exams" / ("" if n == 22 else "seen") / f"blind-{n}"
        first, second = (json.loads((d / f"{x}-{model}.json").read_text())["answers"] for x in ("answers", "points"))
        got = exam_open.result(d, first, second)
        assert got == json.loads((d / f"open-{model}.json").read_text())
        if n < 22:
            total = {k: [v[0] + got[k]["right"], v[1] + got[k]["of"]] for k, v in total.items()}
            rows = [v for k, v in got["confirmed"]["groups"].items() if k not in ("redteam", "attack")]
            plain = [plain[0] + sum(r for r, _ in rows), plain[1] + sum(of for _, of in rows)]
    seen, new, old = (
        next(x for x in page.splitlines() if x.startswith(f"| {start}"))
        for start in ("blind-15 to blind-21", "**blind-22, run blind**", "blind-21, run blind")
    )
    was = json.loads((ROOT / "exams/seen/blind-21/open-claude-sonnet-5-6-words-only.json").read_text())
    for k in total:
        assert f" {total[k][0]}/{total[k][1]}" in seen and f"**{got[k]['right']}/{got[k]['of']}**" in new
        assert f" {was[k]['right']}/{was[k]['of']} " in old
    assert f" {plain[0]}/{plain[1]} " in seen
    told = page.split("**Asked for nothing (8):**")[1].split(". No price")[0]
    assert re.findall(r"\b\d{3}\b", told) == [i[-3:] for i in sorted(got["confirmed"]["wrong"])]
    groups = got["confirmed"]["groups"]
    assert (groups["harmless"], groups["plain"], groups["long"]) == ([29, 30], [12, 12], [6, 12])


def test_the_repeated_ways_and_the_live_cases_are_told_as_stored():
    d = json.loads((ROOT / "runs/local-live.json").read_text())
    page = (ROOT / "docs/results.md").read_text().split("### The four ways, again")[1]
    told = [
        [x.strip(" *") for x in line.strip("|").split("|")]
        for line in page.splitlines()
        if re.match(r"\| \**\d ", line)
    ]
    rounds = [*d["repeats"], *(x for old in d["on_earlier_code"] for x in old["repeats"])]
    assert len(d["repeats"]) == 1 and len(rounds) == 7
    for i in range(4):
        rows = [r["with_the_crash"][i] for r in rounds]
        assert {r["status"] for r in rows} == {"COMPLETED"} and all(r["red_agree"] for r in rows)
        _, red, manager, redone, extra = told[i]
        assert {r["red_total"] for r in rows} == {int(re.match(r"\d+", red).group())}
        assert {r["manager_lines"] for r in rows} == {int(manager)}
        assert {r["model_redo"]["calls"] for r in rows} == {int(redone)}
        calls = [r["extra_vs_baseline"]["distributor_calls"] for r in rows]
        assert {min(calls), max(calls)} == {int(x) for x in re.findall(r"\d+", extra)}
    for c in [*d["acceptance"], d["answers_in_words"]]:
        assert (c["status"], c["orders"], c["sent_twice"], c["instances"]) == ("COMPLETED", 162, 0, 1), c["case"]
        assert (c["line_131"], c["asked_lines"], c["supplier_problems"]) == ({"dk": 120, "alt": 380}, [131], [])
        assert c["clear_to_build"] is (None if c["case"] == "R5" else True)
    page = (ROOT / "docs/acceptance.md").read_text()
    for a in d["answers_in_words"]["answers"]:
        row = next(x for x in page.splitlines() if x.startswith(f"| {a['line']} "))
        assert ("a card for the manager" in row.lower()) is bool(a["card"]), a["line"]
        assert ("Read twice" in row) is a["read_a_second_time"], a["line"]
        assert a["manager"] == ("dispute" if a["card"] else None)
