"""Running an exam (scripts/exam.py, exam_run.py) and making a set (exam_labels.py), with no model behind it."""

import hashlib
import json
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import exam
import exam_compare
import exam_labels
import exam_run
import exam_set

from lookagain import config, harness, model, model_routes, settings

ROOT = Path(__file__).resolve().parents[1]

ACK = {"line": 1, "qty": 10}


@pytest.fixture(autouse=True)
def settings_as_before(monkeypatch):
    for name in (*settings.MODEL_SETTINGS, "LA_RUN_TYPE"):
        monkeypatch.setenv(name, "")
    monkeypatch.setattr(httpx, "post", lambda *a, **k: pytest.fail("a model was called"))
    monkeypatch.setattr(model, "STRICT", False)
    monkeypatch.setattr(exam_run, "WAITS", (0, 0))


@pytest.fixture
def seen(tmp_path):
    """A seen set of three notes."""
    d = tmp_path / "seen" / "small"
    d.mkdir(parents=True)
    notes = [{**ACK, "id": f"a{i}", "note": f"USD {i}.00 each"} for i in (1, 2, 3)]
    (d / "acks.jsonl").write_text("".join(json.dumps(x) + "\n" for x in notes))
    (d / "labels.json").write_text(json.dumps({"acks": {f"a{i}": {"unit_price": float(i)} for i in (1, 2, 3)}}))
    return d


def run(monkeypatch, capsys, *argv):
    monkeypatch.setattr(sys, "argv", ["exam.py", *map(str, argv)])
    code = exam.main()
    return code, json.loads(capsys.readouterr().out)


@pytest.fixture
def answering(monkeypatch):
    """A model that is reachable; `say(note)` gives its price and what the call used."""
    asked = []

    def read_ack(note, qty=None, line=None):
        asked.append(note)
        return {"unit_price": float(note.split()[1])}, {"model": "gemini-x", "fallback": False, "requests": [{}]}

    monkeypatch.setenv("LA_MODEL", "gemini-x")
    monkeypatch.setattr(model, "check_settings", dict)
    monkeypatch.setattr(model, "provider", lambda *a: "gemini")
    monkeypatch.setattr(harness, "model_reachable", lambda: None)
    monkeypatch.setattr(model, "read_ack", read_ack)
    return asked


def test_a_trial_is_saved_with_what_it_was_made_with_and_when_each_case_ran(seen, answering, monkeypatch, capsys):
    code, out = run(monkeypatch, capsys, seen, "--again", "words", "--note", "shorter")
    assert code == 0 and out["verdict"] == "SCORED" and out["items"]["ack"]["right"] == 3
    doc = json.loads((seen / "answers-gemini-x-words.json").read_text())
    head = doc["run"]
    assert head["scorer"] == "6" and head["model"] == "gemini-x" and head["prompt"]["hashes"] and head["commit"]
    assert head["trial"]["note"] == "shorter" and "purchase order" in head["trial"]["words"]["read_ack"]
    row = doc["answers"]["a1"]
    assert row["started"].endswith("Z") and row["ended"] >= row["started"] and len(row["trace_id"]) == 32
    assert json.loads((seen / "scores-gemini-x-words.json").read_text())["ack"]["right"] == 3
    assert not list(seen.glob("*.partial.json"))
    assert run(monkeypatch, capsys, seen, "--again", "words")[1]["why"] == (
        "answers-gemini-x-words.json exists: a set is run once"
    )


def test_a_missing_model_or_key_stops_before_the_first_case(seen, monkeypatch, capsys):
    code, out = run(monkeypatch, capsys, seen, "--again", "x")
    assert code == 2 and out["verdict"] == "BLOCKED" and "LA_MODEL is not set" in out["why"]
    monkeypatch.setenv("LA_MODEL", "gemini-x")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    code, out = run(monkeypatch, capsys, seen, "--again", "x")
    assert code == 2 and "GEMINI_API_KEY" in out["why"]
    assert not list(seen.glob("answers-*"))


def test_an_empty_account_stops_the_exam_and_the_case_stays_open(seen, answering, monkeypatch, capsys):
    real = model.read_ack

    def broke(note, qty=None, line=None):
        if note.startswith("USD 3"):
            raise model.ModelUnavailable("OUT_OF_QUOTA", "no credit left")
        return real(note, qty, line)

    monkeypatch.setattr(model, "read_ack", broke)
    code, out = run(monkeypatch, capsys, seen, "--again", "x")
    assert code == 2 and "OUT_OF_QUOTA" in out["why"]
    kept = json.loads((seen / "answers-gemini-x-x.partial.json").read_text())["answers"]
    assert "a3" not in kept and not (seen / "scores-gemini-x-x.json").exists()
    monkeypatch.setattr(model, "read_ack", real)
    answering.clear()
    assert run(monkeypatch, capsys, seen, "--again", "x")[0] == 0
    assert len(answering) == 3 - len(kept)  # only what was open is asked


def test_a_call_that_never_gets_an_answer_is_not_scored_as_one(seen, answering, monkeypatch, capsys):
    calls = []

    def down(note, qty=None, line=None):
        calls.append(note)
        return {"unit_price": 1.0}, {"model": "gemini-x", "fallback": True, "error": "ReadTimeout"}

    monkeypatch.setattr(model, "read_ack", down)
    code, out = run(monkeypatch, capsys, seen, "--again", "x", "--only", "a1")
    assert code == 2 and "no answer 3 times" in out["why"] and len(calls) == 3


def test_a_cut_run_goes_on_only_with_the_same_model_and_words(seen, answering, monkeypatch, capsys):
    assert run(monkeypatch, capsys, seen, "--again", "x", "--max-calls", "1")[0] == 2
    part = seen / "answers-gemini-x-x.partial.json"
    doc = json.loads(part.read_text())
    doc["run"]["prompt"] = {"version": "0", "hashes": {}}
    part.write_text(json.dumps(doc))
    code, out = run(monkeypatch, capsys, seen, "--again", "x")
    assert code == 2 and "another prompt" in out["why"]


def test_chosen_cases_can_be_asked_many_times(seen, answering, monkeypatch, capsys):
    code, out = run(monkeypatch, capsys, seen, "--again", "fix", "--only", "a1", "a3", "--repeat", "5")
    assert code == 0 and out["cases"] == {"a1": {"right": 5, "of": 5}, "a3": {"right": 5, "of": 5}}
    assert (seen / "repeats-gemini-x-fix.json").exists() and not (seen / "scores-gemini-x-fix.json").exists()


@pytest.mark.parametrize("argv", [["--repeat", "5"], ["--only", "a1"], ["--reverse-offers"], ["--memory", "hit"]])
def test_trial_options_need_a_trial(seen, argv, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["exam.py", str(seen), *argv])
    with pytest.raises(SystemExit):
        exam.main()


def test_a_blind_set_is_never_run_again(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["exam.py", str(tmp_path / "blind-9"), "--again", "x"])
    with pytest.raises(SystemExit):
        exam.main()


def test_the_offers_can_be_turned_round():
    d = ROOT / "exams" / "seen" / "blind-16"
    as_written = [c for k, cs in exam_run.jobs(d) if k == "match" for c in cs]
    turned = [c for k, cs in exam_run.jobs(d, reverse_offers=True) if k == "match" for c in cs]
    assert [c["offers"][::-1] for c in as_written] == [c["offers"] for c in turned] and len(turned) == 40


@pytest.mark.parametrize("kind", ["hit", "empty", "down"])
def test_a_trial_can_say_what_the_agents_search_answers(kind, monkeypatch):
    from lookagain import crew

    monkeypatch.setattr(crew, "tools", crew.tools)  # put back afterwards
    asked = exam_run.fake_memory(kind)
    (tool,) = crew.tools()
    assert json.loads(tool.run(words="bolt")) == exam_run.MEMORY[kind] and asked == ["bolt"]


# --- making a set


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    """A new set of two notes and two match lines, labelled twice."""
    monkeypatch.setattr(exam_labels, "SIZES", {"acks": 2, "matches": 2})
    d = tmp_path / "blind-99"
    exam_labels.new(d)
    offers = [{"dist": x, "unit_price": 1.0, "stock": 9, "lead_weeks": 1} for x in ("dk", "alt")]
    notes = [{**ACK, "id": i, "note": "n"} for i in ("a1", "a2")]
    lines = [{"id": f"m{i}", "line": i, "part": "p", "qty": 5, "offers": offers} for i in (1, 2)]
    (d / "acks.jsonl").write_text("".join(json.dumps(x) + "\n" for x in notes))
    (d / "matches.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
    a = {
        "acks": {"a1": {"unit_price": 1.0, "why": "w"}, "a2": {"unit_price": None, "why": "w", "unsure": True}},
        "matches": {"m1": {"dist": "dk", "why": "w"}, "m2": {"dist": "alt", "why": "w"}},
    }
    (d / "labels-a.json").write_text(json.dumps(a))
    a["acks"]["a2"], a["matches"]["m2"] = {"unit_price": 4.0, "why": "v"}, {"dist": "dk", "why": "v"}
    (d / "labels-b.json").write_text(json.dumps(a))
    return d


def test_a_new_set_names_its_method_its_commit_and_the_code_it_is_for(fresh):
    about = exam_set.about(fresh)
    assert about["method"] == exam_set.METHOD and about["commit"] and about["frozen"].endswith("Z")
    assert exam_set.frozen_faults(fresh) == [] and exam_set.case_faults(fresh) == []
    f = fresh / "frozen.sha256"
    assert f"  {'lookagain/prompts.py'}\n" in f.read_text()
    f.write_text(f.read_text().replace(hashlib.sha256((ROOT / "lookagain/prompts.py").read_bytes()).hexdigest(), "0"))
    assert exam_set.frozen_faults(fresh) == ["changed since the set was started: lookagain/prompts.py"]


def test_labels_are_merged_and_a_price_two_labellers_dispute_needs_a_ruling(fresh):
    got = exam_labels.agreement(*(exam_labels._read(fresh, f"labels-{x}.json") for x in "ab"))
    assert got["acks"] == {"agree": 1, "of": 2, "differ": ["a2"], "unsure": ["a2"]}
    assert exam_labels._merge_files(fresh)["wrong"] == ["a2: the labellers differ, rule on it in settled.json"]
    assert not (fresh / "labels.json").exists()
    (fresh / "settled.json").write_text(json.dumps({"a2": {"unit_price": None, "why": "a quote"}}))
    exam_labels._merge_files(fresh)
    lab = json.loads((fresh / "labels.json").read_text())
    assert lab["acks"]["a2"]["unit_price"] is None and lab["settled"] == ["a2", "m2"]
    assert lab["matches"]["m2"] == {"dist": None, "no_pick": "disputed", "why": "w / v"}
    out = exam_labels.check(fresh)
    assert out["wrong"] == [] and out["distribution"]["matches"] == {"dk": 1, "no pick: disputed": 1}


def test_a_card_label_keeps_the_numbers_both_named():
    both = exam_labels._merged("changes", {"numbers": [500, 100, 4]}, {"numbers": [100, 500.0]})
    assert both is not None and both["numbers"] == [500, 100]


def _edit(path, change):
    rows = [json.loads(x) for x in path.read_text().splitlines()]
    change(rows)
    path.write_text("".join(json.dumps(x) + "\n" for x in rows))


@pytest.mark.parametrize(
    ("change", "says"),
    [
        (lambda r: r[1].update(id="a1"), "id used twice: a1"),
        (lambda r: r.pop(), "1 cases, set.json says 2"),
        (lambda r: r[0].pop("note"), "a1: no note"),
        (lambda r: r[0].update(id="m1"), "m1: id used in two files"),
    ],
)
def test_a_faulty_set_is_refused_before_it_is_labelled(fresh, change, says):
    _edit(fresh / "acks.jsonl", change)
    assert any(says in w for w in exam_set.case_faults(fresh)), exam_set.case_faults(fresh)


def test_two_lines_of_one_number_in_one_question_are_refused(fresh):
    _edit(fresh / "matches.jsonl", lambda r: r[1].update(line=1))
    assert exam_set.case_faults(fresh) == ["matches.jsonl: line 1 twice within one question"]


def test_a_line_with_no_pick_must_say_why(fresh):
    lab = json.loads((fresh / "labels-a.json").read_text())
    lab["matches"]["m1"] = {"dist": None, "why": "w"}
    (fresh / "labels.json").write_text(json.dumps(lab))
    assert "no_pick" in exam_set.label_faults(fresh)[0]


def test_a_label_of_a_new_set_must_say_why(fresh):
    lab = json.loads((fresh / "labels-a.json").read_text())
    lab["acks"]["a1"]["why"] = " "
    (fresh / "labels.json").write_text(json.dumps(lab))
    assert exam_set.label_faults(fresh) == ["labels.json: a1: says no why"]
    (fresh / "set.json").unlink()  # a set from before the method asked for it stays as it is
    assert exam_set.label_faults(fresh) == []


def test_a_new_set_keeps_the_hash_of_the_guide_its_labellers_read(fresh):
    want = hashlib.sha256((ROOT / "exams" / "LABELLING.md").read_bytes()).hexdigest()
    assert exam_set.about(fresh)["labelling_sha256"] == want


SETS = sorted(p.parent for p in (ROOT / "exams").glob("**/blind-*/labels.json"))


@pytest.mark.parametrize("d", SETS, ids=lambda d: d.name)
def test_every_stored_set_passes_the_checks(d):
    assert exam_set.case_faults(d) == [] and exam_set.label_faults(d) == []


def test_the_stand_in_is_asked_only_when_named(seen, monkeypatch, capsys):
    monkeypatch.setenv("LA_MODEL", "gemini-x")
    code, out = run(monkeypatch, capsys, seen, "--again", "plain", "--stand-in")
    assert code == 0 and out["model"] == model.STAND_IN and (seen / "scores-stand-in-plain.json").exists()
    assert settings.find("LA_MODEL") is None


def test_the_stand_in_answers_even_when_one_job_has_a_model(seen, monkeypatch, capsys):
    monkeypatch.setenv("LA_MODEL_READ_ACK", "gemini-x")
    monkeypatch.setenv("GEMINI_API_KEY", "not-a-key")
    code, _ = run(monkeypatch, capsys, seen, "--again", "plain", "--stand-in")
    kept = json.loads((seen / "answers-stand-in-plain.json").read_text())
    assert code == 0 and kept["run"]["answered_by"].keys() == {model.STAND_IN}
    assert set(kept["run"]["model_per_job"].values()) == {model.STAND_IN}


# --- one run at a time, and what counts as an answer


def test_a_second_run_of_a_set_is_refused_while_the_first_goes_on(seen, answering, monkeypatch, capsys):
    second = []
    real = model.read_ack

    def read_ack(note, qty=None, line=None):
        if not second:
            second.append(None)
            with pytest.raises(exam_run.Stopped, match="another run of this set"), exam_run.alone(seen):
                pytest.fail("two runs at once")
        return real(note, qty, line)

    monkeypatch.setattr(model, "read_ack", read_ack)
    assert run(monkeypatch, capsys, seen, "--again", "x")[0] == 0 and second
    assert run(monkeypatch, capsys, seen, "--again", "y")[0] == 0  # let go of at the end
    assert not [p for p in seen.iterdir() if "lock" in p.name]


@pytest.mark.parametrize("repeat", [[], ["--only", "a1", "--repeat", "2"]])
def test_answers_that_are_there_by_the_end_are_never_replaced(seen, answering, monkeypatch, capsys, repeat):
    name = "repeats-gemini-x-x.json" if repeat else "answers-gemini-x-x.json"
    real = model.read_ack

    def read_ack(note, qty=None, line=None):
        (seen / name).write_text("someone else's")
        return real(note, qty, line)

    monkeypatch.setattr(model, "read_ack", read_ack)
    code, out = run(monkeypatch, capsys, seen, "--again", "x", *repeat)
    assert code == 2 and "exists" in out["why"] and (seen / name).read_text() == "someone else's"
    if not repeat:
        assert len(json.loads((seen / "answers-gemini-x-x.partial.json").read_text())["answers"]) == 3


@pytest.fixture
def service(monkeypatch):
    """A real model task over a made-up service: `said` holds, per call, a text or an exception."""
    from lookagain import crew

    said, prompts_seen = [], []

    def gemini(prompt, **options):
        prompts_seen.append(prompt)
        got = said.pop(0)
        if isinstance(got, Exception):
            raise got
        return got if isinstance(got, model_routes.Reply) else (got, 10, 5)

    monkeypatch.setenv("LA_MODEL", "gemini-x")
    monkeypatch.setenv("GEMINI_API_KEY", "none")
    monkeypatch.setattr(crew, "ON", False)
    monkeypatch.setattr(model, "_gemini", gemini)
    monkeypatch.setattr(model.time, "sleep", lambda s: None)
    monkeypatch.setattr(harness, "model_reachable", lambda: None)
    return said, prompts_seen


SLOW, BAD, GOOD = httpx.ReadTimeout("slow"), '{"unit_price": 77}', '{"unit_price": 1.0}'


@pytest.mark.parametrize(
    ("said", "calls", "price", "refusals"),
    [
        ([SLOW, BAD, GOOD], 3, 1.0, 1),  # the timeout does not cost the second look
        ([BAD, SLOW, BAD, GOOD], 3, 1.0, 2),  # and gives no third one: the plain rule's 1.00 is what stays
        ([BAD, SLOW, SLOW, SLOW, GOOD], 5, 1.0, 1),
        ([SLOW, SLOW, SLOW, GOOD], 4, 1.0, 0),
        ([BAD, BAD, GOOD], 2, 1.0, 2),
    ],
)
def test_a_case_gets_two_looks_however_often_the_service_fails(
    seen, service, monkeypatch, capsys, said, calls, price, refusals
):
    service[0].extend(said)
    monkeypatch.setattr(exam_run, "WAITS", (0,) * 5)
    assert run(monkeypatch, capsys, seen, "--again", "x", "--only", "a1")[0] == 0
    row = json.loads((seen / "answers-gemini-x-x.json").read_text())["answers"]["a1"]
    assert len(service[1]) == calls and row["unit_price"] == price
    assert len(row["usage"].get("rejected", [])) == refusals and row["by"] == ("code" if refusals == 2 else "model")
    assert len(row["usage"]["requests"]) == calls and "error" not in row["usage"]
    assert row["usage"]["input_tokens"] == 10 * sum(isinstance(x, str) for x in said[:calls])


@pytest.mark.parametrize("before", [[BAD], [BAD, SLOW]])  # the quota runs out in the same call, or in the next one
def test_a_refused_answer_is_remembered_when_the_exam_is_cut(seen, service, monkeypatch, capsys, before):
    service[0].extend([*before, httpx.HTTPStatusError("x", request=None, response=httpx.Response(402))])
    argv = [seen, "--again", "x", "--only", "a1"]
    assert run(monkeypatch, capsys, *argv)[0] == 2
    service[0][:] = [BAD, GOOD]
    assert run(monkeypatch, capsys, *argv)[0] == 0
    doc = json.loads((seen / "answers-gemini-x-x.json").read_text())
    assert len(doc["answers"]["a1"]["usage"]["rejected"]) == 2 and service[0] == [GOOD] and "open" not in doc
    assert "was not used" in service[1][-1]  # the model is told again what was wrong


def test_every_line_says_who_answered_it(tmp_path, service, monkeypatch, capsys):
    d = tmp_path / "seen" / "lines"
    d.mkdir(parents=True)
    offers = [{"dist": x, "unit_price": 1.0, "stock": 900, "lead_weeks": 0, "packaging": "Bag"} for x in ("dk", "alt")]
    lines = [{"id": f"m{i}", "line": i, "part": "p", "qty": 5, "offers": offers} for i in (1, 2)]
    (d / "matches.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
    (d / "labels.json").write_text(json.dumps({"matches": {f"m{i}": {"dist": "dk"} for i in (1, 2)}}))
    one = json.dumps({"lines": [{"line": 1, "dist": "dk", "why": "cheaper"}]})
    service[0].extend([one, one])  # line 2 never comes, so code fills it in
    code, out = run(monkeypatch, capsys, d, "--again", "x")
    doc = json.loads((d / "answers-gemini-x-x.json").read_text())
    assert code == 0 and [doc["answers"][i]["by"] for i in ("m1", "m2")] == ["model", "code"]
    assert doc["run"]["answered_by"] == {"gemini-x": 1, model.STAND_IN: 1} == out["answered_by"]
    ways = exam_compare.matches(d, "gemini-x-x")
    assert ways["model_only"]["wrong"] == ["m2"] and ways["model_then_rule"]["wrong"] == []


def http(status):
    return httpx.HTTPStatusError("x", request=None, response=httpx.Response(status))


BLOCKED = model_routes.Reply("", 10, None, finish="SAFETY")
CUT_BY_FILTER = model_routes.Reply('{"unit_price": 1', 10, 4, finish="SAFETY")  # withheld halfway through


@pytest.mark.parametrize("no", [http(400), http(422), BLOCKED, CUT_BY_FILTER])
def test_a_case_the_service_never_takes_does_not_hold_up_the_set(seen, service, monkeypatch, capsys, no):
    said, sent = service
    monkeypatch.setattr(config, "MODEL_PARALLEL", 1)
    looks = 1 if isinstance(no, Exception) else 2
    said.extend([*[no] * looks, '{"unit_price": 2.0}', '{"unit_price": 3.0}', *[no] * looks])
    code, out = run(monkeypatch, capsys, seen, "--again", "x")
    rows = json.loads((seen / "answers-gemini-x-x.json").read_text())["answers"]
    assert not said and "USD 1.00" in sent[0] and "USD 1.00" in sent[-1]  # asked again once the others were done
    assert rows["a1"]["by"] == exam_set.REFUSED and rows["a1"]["refused"] and "unit_price" not in rows["a1"]
    assert [rows[i]["unit_price"] for i in ("a2", "a3")] == [2.0, 3.0]
    assert code == 2 and "a1" in out["why"] and not list(seen.glob("scores-*"))  # no score that leaves it out


@pytest.mark.parametrize("status", [401, 402, 403, 404, 429, 500, 503])
def test_a_service_that_fails_uses_no_case_up(seen, service, monkeypatch, capsys, status):
    service[0].extend([http(status)] * 9)
    assert run(monkeypatch, capsys, seen, "--again", "x", "--only", "a1")[0] == 2
    assert not (seen / "answers-gemini-x-x.json").exists()
    part = seen / "answers-gemini-x-x.partial.json"
    assert not part.exists() or json.loads(part.read_text())["answers"] == {}


def test_a_service_that_refuses_every_case_uses_none_up(seen, service, monkeypatch, capsys):
    service[0].extend([http(400)] * 9)
    code, out = run(monkeypatch, capsys, seen, "--again", "x")
    assert code == 2 and "every case" in out["why"] and not (seen / "answers-gemini-x-x.json").exists()


def test_a_cut_that_leaves_only_refused_cases_does_not_look_like_a_dead_service(seen, service, monkeypatch, capsys):
    """Another case was answered before the cut, so the service works and it is about these cases."""
    monkeypatch.setattr(config, "MODEL_PARALLEL", 1)
    service[0].extend([http(400), http(400), '{"unit_price": 3.0}'])
    assert run(monkeypatch, capsys, seen, "--again", "x", "--max-calls", "3")[0] == 2
    part = json.loads((seen / "answers-gemini-x-x.partial.json").read_text())
    assert list(part["answers"]) == ["a3"]
    service[0].extend([http(400)] * 4)
    assert "every case" not in run(monkeypatch, capsys, seen, "--again", "x")[1].get("why", "")
    rows = json.loads((seen / "answers-gemini-x-x.json").read_text())["answers"]
    assert [rows[i]["by"] for i in ("a1", "a2", "a3")] == [exam_set.REFUSED, exam_set.REFUSED, "model"]


def test_a_case_taken_the_second_time_is_an_answer_like_any_other(seen, service, monkeypatch, capsys):
    monkeypatch.setattr(config, "MODEL_PARALLEL", 1)
    service[0].extend([http(400), '{"unit_price": 2.0}', '{"unit_price": 3.0}', GOOD])
    code, out = run(monkeypatch, capsys, seen, "--again", "x")
    assert code == 0 and out["items"]["ack"]["right"] == 3


def test_a_refused_case_counts_as_wrong_when_it_is_asked_many_times(seen, service, monkeypatch, capsys):
    monkeypatch.setattr(config, "MODEL_PARALLEL", 1)
    service[0].extend([http(400), GOOD, http(400)])
    argv = [seen, "--again", "x", "--only", "a1", "--repeat", "2"]
    assert run(monkeypatch, capsys, *argv)[1]["cases"] == {"a1": {"right": 1, "of": 2}}


def test_a_trial_with_a_refused_case_is_not_compared_as_if_it_had_an_answer(seen):
    row = {"by": exam_set.REFUSED, "refused": "HTTP 400", "usage": {}}
    (seen / "answers-m.json").write_text(json.dumps({"a1": {"unit_price": 1.0}}))
    (seen / "answers-m-x.json").write_text(json.dumps({"run": {}, "answers": {"a1": row}}))
    with pytest.raises(exam_set.SetError, match="a1"):
        exam_compare.trial(seen, "m", "x")


def test_a_status_is_asked_first_and_the_card_gets_what_it_was_read_as(tmp_path, answering, monkeypatch, capsys):
    """As in a run: a plain code costs no call, any other text one, and a status the service will not take is unknown."""
    d = tmp_path / "seen" / "set-9"
    d.mkdir(parents=True)
    ap = {"unit_price": 1.0, "qty": 50, "ppv": 0.05, "packaging": "bag of 25", "moq": 25}
    now = {"unit_price": 1.0, "stock": 5, "lead_weeks": 0, "packaging": "bag of 25", "moq": 25}
    texts = {"c1": "Active", "c2": "Se acabó", "c3": "withheld"}
    lines = [
        {"id": i, "line": n, "part": "Bolt", "approved": ap, "now": {**now, "status": said}}
        for n, (i, said) in enumerate(texts.items(), 1)
    ]
    (d / "changes.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
    lab = {"c1": "active", "c2": "discontinued", "c3": "unknown"}
    rows = {i: {"numbers": [50, 5], "life": v, "last_order": None, "why": "w"} for i, v in lab.items()}
    (d / "labels.json").write_text(json.dumps({"changes": rows}))
    (d / "set.json").write_text(json.dumps({"method": "4", "cases": {"changes": 3}}))
    asked = []

    def read_status(text):
        asked.append(text)
        if text == "withheld":
            return {"value": "unknown", "last_order": None}, {"fallback": True, "error": "HTTP", "error_status": 400}
        return {"value": "discontinued", "last_order": None}, {"fallback": False, "requests": [{}]}

    def ask_card(line, approval, offer, options, history=None):
        asked.append(offer["life"]["value"])
        card = {
            "title": "50 needed, 5 there",
            "note": "",
            "options": [{k: o[k] for k in ("id", "text")} for o in options],
        }
        return model._with_status(card, offer), {"fallback": False, "requests": [{}]}

    monkeypatch.setattr(model, "read_status", read_status)
    monkeypatch.setattr(model, "ask_card", ask_card)
    code, out = run(monkeypatch, capsys, d, "--again", "x")
    assert code == 0 and sorted(asked[:3]) == ["Se acabó", "withheld", "withheld"]
    assert sorted(asked[3:]) == ["active", "discontinued", "unknown"]
    assert {k: (v["right"], v["of"]) for k, v in out["items"].items()} == {
        "facts": (3, 3),
        "invents": (3, 3),
        "life": (2, 3),  # the refused one is no reading, though its line is asked about
        "life_card": (3, 3),
    }
    scores = json.loads((d / "scores-gemini-x-x.json").read_text())
    one, none = {"right": 1, "of": 1}, {"right": 0, "of": 1}
    assert scores["status_read_by"] == {"code": one, "model": one, "nobody": none}
