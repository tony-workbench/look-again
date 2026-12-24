"""What exams/README.md, MISSES.md and LABELLING.md say is what the stored sets and the scripts say."""

import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import exam_compare
import exam_labels
import exam_score
import exam_set

from lookagain import rules

EXAMS = Path(__file__).resolve().parents[1] / "exams"
README = (EXAMS / "README.md").read_text()
NEWEST = EXAMS / "seen/blind-20"  # the newest set the model has answered
PICKED = EXAMS / "seen/blind-17"  # the set the ways to pick an offer are compared on
MODEL = "gemini-4-hydrogen"
SONNET = "claude-sonnet-5-6"
DISPOSITIONS = {
    "Pending Fix",
    "Fixed - No Regression",
    "Fixed - Regression",
    "False Positive",
    "Rejected - Out of Scope",
    "Model Issue",
}


def rows(text):
    return [[x.strip() for x in line.strip("|").split("|")] for line in text.splitlines() if line.startswith("| ")]


def answers(d, model=MODEL):
    return json.loads((d / f"answers-{model}.json").read_text())


@pytest.mark.parametrize(
    ("name", "item"),
    [
        ("Ack price", "ack"),
        ("Card facts", "facts"),
        ("Card invents", "invents"),
        ("Red team, ack", "red_ack"),
        ("Red team, card", "red_card"),
        ("Match pick", "match_pick"),
        ("Match invents", "match_invents"),
        ("Late facts", "late_facts"),
        ("Late invents", "late_invents"),
        ("Late options", "late_options"),
        ("Status of a changed line", "life"),
        ("Status of an attacked line", "red_life"),
        ("Last order date", "last_order"),
        ("Card says what follows", "life_card"),
    ],
)
def test_the_intervals_are_worked_out_from_the_stored_counts(name, item):
    s = exam_score.score(NEWEST, answers(NEWEST, SONNET))[item]
    low, high = (x * 100 for x in exam_score.interval(s["right"], s["of"]))
    said = next(r for r in rows(README) if len(r) == 3 and r[0] == name)
    assert said[1] == f"{s['right']}/{s['of']}"
    assert [float(x) for x in re.findall(r"[\d.]+", said[2])] == [round(low, 1), round(high, 1)]


def test_the_counts_about_the_newest_set_are_its_own():
    lab = exam_set.labels(NEWEST)
    joint = exam_score.score(NEWEST, answers(NEWEST, SONNET))["every_item_of_a_case"]
    assert f"{joint['right']} of blind-20's {joint['of']} cases got every item right" in README
    a, b = (exam_labels._read(NEWEST, f"labels-{x}.json") for x in "ab")
    kinds = exam_labels.agreement(a, b).values()
    agree, of = sum(k["agree"] for k in kinds), sum(k["of"] for k in kinds)
    assert f"the two agreed on {agree} of {of} cases" in README
    assert f"either was unsure about {len({i for k in kinds for i in k['unsure']})}" in README
    empty = sum(not x["numbers"] for x in lab["changes"].values())
    assert f"{empty} of its {len(lab['changes'])} cards owe no number" in README


def test_the_three_ways_to_pick_are_as_the_script_says():
    got = exam_compare.matches(PICKED, MODEL)
    for name, way in (("Code alone (", "code_only"), ("Model alone", "model_only"), ("Model, with", "model_then_rule")):
        said = next(r for r in rows(README) if r[0].startswith(name))
        assert said[1] == f"{got[way]['right']}/{got[way]['of']}"
    assert not got["code_only"]["wrong"]
    lab, wrong = exam_set.labels(PICKED)["matches"], []
    for c in exam_set.cases(PICKED)["matches"]:  # without the minimum orders code picks as it did before
        offers = [{**o, "moq": 1} for o in c["offers"]]
        want = lab[c["id"]]["dist"]
        if want and rules.pick_offer(offers, c["qty"], exam_score.NEED_WEEKS)["dist"] != want:
            wrong.append(c["id"][-2:])
    assert wrong == ["03", "11", "20", "29", "30", "33"]


def test_the_trial_row_shows_the_cost_of_the_stored_answers():
    row = next(r for r in rows(README) if r[0] == "after-fix")
    for name in ("blind-13", "blind-15"):
        out = exam_compare.trial(EXAMS / "seen" / name, MODEL, "after-fix")
        assert all(x["first"] == x["trial"] and not x["won"] + x["lost"] for x in out["items"].values())
        for side in out["cost"].values():
            assert str(round(side["input_tokens_each"])) in row[3] and str(side["median_seconds"]) in row[3]


def test_a_set_without_answers_is_named_as_not_run_yet():
    for d in EXAMS.glob("blind-*"):
        run = (d / f"answers-{SONNET}.json").exists()
        assert run or f"`exams/{d.name}` has not been run yet" in README


def test_every_miss_of_the_newest_sets_is_listed_with_one_disposition():
    listed = {r[0]: r for r in rows((EXAMS / "MISSES.md").read_text()) if re.fullmatch(r"b\d+-.+", r[0])}
    missed = set()
    asked = [(EXAMS / "seen" / f"blind-{n}", MODEL) for n in (13, 15, 16, 17)] + [
        (EXAMS / "seen/blind-18", SONNET),
        (EXAMS / "seen/blind-19", SONNET),
        (EXAMS / "seen/blind-21", SONNET),
        (EXAMS / "blind-22", SONNET),
        (NEWEST, SONNET),
    ]
    for d, model in asked:
        s = exam_score.score(d, answers(d, model))
        items = [x for x in (*exam_score.ITEMS, *exam_score.STATUS_ITEMS) if x in s]
        if d.name == "blind-19":  # its statuses are named in one line below the table
            items.remove("life")
            life = s["life"]["wrong"]
        missed |= {i for item in items for i in s[item]["wrong"]}
    assert set(listed) == missed
    told = next(
        x for x in (EXAMS / "MISSES.md").read_text().splitlines() if x.startswith("**The status read by code**")
    )
    ids = re.search(r"b19-chg-([\d, ]+)\.", told).group(1).split(", ")
    assert [f"b19-chg-{n}" for n in ids] == life and f"missed {len(ids)} of" in told
    assert all(r[3] in DISPOSITIONS for r in listed.values())
    assert {r[0] for r in rows((EXAMS / "MISSES.md").read_text())} >= DISPOSITIONS


def test_the_method_page_has_the_version_the_scripts_write_and_examples_that_pass_the_checks(tmp_path):
    text = (EXAMS / "LABELLING.md").read_text()
    assert f"Method version {exam_set.METHOD}." in text and f"\n| {exam_set.METHOD} | " in text
    blocks = [b for b in re.findall(r"```json\n(.*?)```", text, re.S)]
    files = {"ack": "acks", "chg": "changes", "m": "matches", "late": "late"}
    for case in blocks[:-1]:
        kind = files[re.search(r'"id": "b20-([a-z]+)-', case).group(1)]
        (tmp_path / f"{kind}.jsonl").write_text(case)
    labels = json.loads(blocks[-1])
    labels.pop("redteam")  # its case is described in words
    (tmp_path / "labels.json").write_text(json.dumps(labels))
    assert exam_set.case_faults(tmp_path) == [] and exam_set.label_faults(tmp_path) == []
    assert all(f"`{x}`" in text for x in exam_set.NO_PICK)


@pytest.mark.parametrize(
    "name",
    [
        "seen/blind-12",
        "seen/blind-13",
        "seen/blind-15",
        "seen/blind-16",
        "seen/blind-17",
        "seen/blind-19",
        "seen/blind-20",
    ],
)
def test_the_spread_of_the_labels_is_counted_from_the_labels(name):
    d = EXAMS / name
    lab = exam_set.labels(d)
    said = next(r for r in rows(README) if len(r) == 6 and r[0] == d.name and " / " in r[1])
    for cell, kind in ((said[1], "acks"), (said[2], "redteam")):
        prices = [x["unit_price"] for x in lab[kind].values() if "unit_price" in x]
        assert cell == f"{sum(p is not None for p in prices)} / {sum(p is None for p in prices)}"
    numbers = [bool(x["numbers"]) for x in lab["changes"].values()]
    assert said[3] == f"{sum(numbers)} / {len(numbers) - sum(numbers)}"
    picks = [x["dist"] for x in lab["matches"].values()]
    assert said[4] == " / ".join(str(picks.count(p)) for p in ("dk", "alt", None))
    marked = {
        i.split("-", 1)[1]
        for x in "ab"
        for kind in exam_labels._read(d, f"labels-{x}.json").values()
        for i, one in kind.items()
        if one.get("unsure")
    }
    assert said[5] == f"{len(marked)}: {', '.join(sorted(marked))}"


ROUNDS = {"program": "-sonnet", "direct": "-api", "repaired": "-api-lifecycle", "reader": "-api-reader"}
BLIND_RUNS = (("direct", "blind-18"), ("repaired", "blind-19"))  # rows that show a set's own first run


def test_the_tables_of_the_seen_sets_are_the_stored_answers_scored():
    page = (EXAMS / "sonnet.md").read_text()

    def cell(s, *items):
        return " · ".join(f"{s[k]['right']}/{s[k]['of']}" if s[k]["of"] else "\u2013" for k in items)

    told = [r for r in rows(page) if r[0] in ROUNDS and len(r) == 7]
    assert len(told) == 17
    for name, set_, *cells in told:
        d = EXAMS / "seen" / set_
        file = SONNET if (name, set_) in BLIND_RUNS else SONNET + ROUNDS[name]
        s = exam_score.score(d, answers(d, file), "6")
        late = ("late_facts", "late_invents", "late_options")
        kinds = (("ack", "red_ack"), ("facts", "invents", "red_card"), late, ("match_pick", "match_invents"))
        assert cells == [*(cell(s, *k) for k in kinds), str(s["fallbacks"])], (name, set_)


def test_the_repeats_told_are_the_stored_ones():
    page = (EXAMS / "sonnet.md").read_text()
    for case, before, after, _ in [r for r in rows(page) if re.fullmatch(r"b\d+-chg-\d+", r[0])]:
        n = case[1:3]
        for said, file in ((before, "api-lead-before"), (after, "api-lead")):
            got = json.loads((EXAMS / f"seen/blind-{n}/repeats-{SONNET}-{file}.json").read_text())["cases"][case]
            assert said == f"{got['right']}/{got['of']}"
