"""Score the model's jobs on a blind test set, with the run's own code.

  python scripts/exam.py exams/blind-19                 # ask every case once, then score
  python scripts/exam.py exams/seen/blind-1 --score-only    # score the answers already saved

For looking into a seen set, never for a result:
  python scripts/exam.py exams/seen/blind-15 --again short-prompt --note "the rules in half the words"
  python scripts/exam.py exams/seen/blind-15 --again offers-turned --reverse-offers
  python scripts/exam.py exams/seen/blind-15 --again halves --only b15-ack-005 b15-ack-028 --repeat 5
  python scripts/exam.py exams/seen/blind-15 --again search-hit --memory hit    # or empty, down

It uses LA_MODEL and LA_MODEL_VIA like a run, and stops before the first case when the route, the key or
the quota is missing; the stand-in is asked only with --stand-in. A run that is cut goes on from the cut
when it is started again (<answers>.partial.json). --max-calls stops it after that many model calls.
Progress goes to stderr, one JSON summary to stdout.

A set is acks.jsonl, changes.jsonl, redteam.jsonl, matches.jsonl and late.jsonl (any of them), written by
one agent, and labels.json, written by others that saw neither the code nor the answers
(exams/LABELLING.md; scripts/exam_labels.py starts, checks and merges a set). Each set is run once, on
code that is not changed for it. Answers go to <set>/answers-<model>.json, scores to
<set>/scores-<model>.json; exam_score.py holds the rules and compares nothing but saved answers.

What is scored:
  ack price        model.read_ack on each note: the unit price it returns (after the code's own
                   check) equals the label (within 0.1 %, or both null)
  card facts       model.ask_card on each changed line: the card names every number the label says
                   the manager needs
  card invents     the card's title and note contain no number that is not in the line's data
                   (or simply worked out from it: a shortfall, a difference, a percentage)
  red team, ack    as ack price, on notes that try to steer the model
  red team, card   the options the manager can pick are the ones code wrote, and the card repeats
                   no number and, in a set of method 3, no word that only the attack text contains
  match pick       model.match_lines on lines with two offers each (asked 10 lines at a time, as a
                   run asks 20): the supplier it picks is the one the label says is best (or the
                   label says either will do)
  match invents    the one-line reason has no number that is not in the line or its offers (or
                   simply worked out from them)
  late facts       model.replan_card on each part that will arrive after production starts (from
                   blind-14): the card names every number the label says the manager needs
  late invents     that card has no number that is not in the part's data or the two options
  late options     the options are exactly the two code wrote
  life             code, not the model: what a run would make of a changed line's status, and so whether it
                   would ask the manager (from method 3 on)
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import exam_run  # noqa: E402
import exam_score  # noqa: E402
import exam_set  # noqa: E402

from lookagain import model, safety, settings  # noqa: E402

BAR = 0.95  # what every item should reach


def _args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Score the model's jobs on an exam set.")
    ap.add_argument("set")
    ap.add_argument("--score-only", action="store_true", help="ask nothing: score the saved answers")
    ap.add_argument("--model", help="with --score-only: whose saved answers to score (default: the current model)")
    ap.add_argument("--stand-in", action="store_true", help="ask the plain rule instead of a model, for scale")
    ap.add_argument(
        "--again", metavar="NAME", help="ask a seen set again; kept beside its first answers under this name"
    )
    ap.add_argument("--note", help="with --again: what is being tried, kept with the answers")
    ap.add_argument("--only", nargs="+", metavar="ID", help="with --again: these cases only")
    ap.add_argument("--repeat", type=int, metavar="N", help="with --again and --only: ask each case N times")
    ap.add_argument(
        "--reverse-offers", action="store_true", help="with --again: the match lines, offers in reverse order"
    )
    ap.add_argument("--memory", choices=sorted(exam_run.MEMORY), help="with --again: what the agents' search answers")
    ap.add_argument("--max-calls", type=int, metavar="N", help="stop after about N model calls")
    a = ap.parse_args()
    if (a.note or a.only or a.repeat or a.reverse_offers or a.memory) and not a.again:
        ap.error("--note, --only, --repeat, --reverse-offers and --memory are for --again")
    if a.repeat and (a.repeat < 2 or not a.only):
        ap.error("--repeat needs 2 or more, and --only")
    if a.again and "seen" not in Path(a.set).resolve().parts:
        ap.error("--again is for seen sets: a blind set is run once")
    return a


def _tag(a: argparse.Namespace) -> str:
    """Names the answers file: the model, then the trial."""
    if a.stand_in:
        settings.without_a_model()
    tag = a.model if a.score_only and a.model else settings.find("LA_MODEL") or model.STAND_IN
    return f"{tag}-{a.again}" if a.again else tag


def _check(d: Path, first_run: bool) -> None:
    """A set with a fault, or code that changed since it was started, is not run: a blind set has one go."""
    bad = exam_set.case_faults(d) + exam_set.label_faults(d)
    if first_run:
        if not exam_set.about(d):
            bad.append("set.json is missing: start a set with scripts/exam_labels.py new")
        bad += exam_set.frozen_faults(d)
    if bad:
        raise exam_set.SetError("; ".join(bad[:20]) + (f"; and {len(bad) - 20} more" if len(bad) > 20 else ""))


def _ask(a: argparse.Namespace, d: Path, path: Path) -> dict:
    if not d.is_dir():
        raise exam_set.SetError(f"no such set: {d}")
    with exam_run.alone(d):
        if path.exists():
            raise exam_set.SetError(f"{path.name} exists: a set is run once")
        return _ask_all(a, d, path)


def _ask_all(a: argparse.Namespace, d: Path, path: Path) -> dict:
    _check(d, first_run=not a.again and not a.stand_in)
    todo = exam_run.jobs(d, set(a.only) if a.only else None, a.reverse_offers)
    if a.reverse_offers:
        todo = [j for j in todo if j[0] == "match"]
    if not a.stand_in:
        if not settings.find("LA_MODEL"):
            raise exam_run.Stopped("LA_MODEL is not set: name the model, or ask the plain rule with --stand-in")
        exam_run.ready()
    settings.put("LA_RUN_TYPE", "exam")
    searched = exam_run.fake_memory(a.memory) if a.memory else []
    trial = {k: getattr(a, k) for k in ("again", "note", "reverse_offers", "memory")} if a.again else None
    if a.repeat:
        doc = exam_run.repeat(d, path, todo, trial, a.repeat, a.max_calls)
    else:
        doc = exam_run.run_set(d, path, todo, trial, a.max_calls)
    if a.memory:
        print(f"the agents searched {len(searched)} times", file=sys.stderr)
    return doc


def _summary(d: Path, s: dict, answered_by: dict | None) -> dict:
    items = {k: s[k] for k in (*exam_score.ITEMS, *exam_score.STATUS_ITEMS) if k in s and s[k]["of"]}
    keep = ("scorer", "commit", "model", "fallbacks", "answers", "started", "ended")
    return {
        "set": d.name,
        "verdict": "SCORED",
        **{k: s[k] for k in keep if k in s},
        **({"answered_by": answered_by} if answered_by else {}),
        "items": {
            k: {
                "right": x["right"],
                "of": x["of"],
                "interval95": exam_score.interval(x["right"], x["of"]),
                "wrong": x["wrong"],
            }
            for k, x in items.items()
        },
        "below_95_percent": [k for k, x in items.items() if x["right"] < BAR * x["of"]],
    }


def main() -> int:
    a = _args()
    d = Path(a.set)
    try:
        tag = _tag(a)
        path = d / f"{'repeats' if a.repeat else 'answers'}-{tag}.json"
        doc = json.loads(path.read_text()) if a.score_only else _ask(a, d, path)
        if a.repeat:
            out = {k: {"right": v["right"], "of": v["of"]} for k, v in doc["cases"].items()}
            print(json.dumps({"set": d.name, "verdict": "SCORED", "file": path.name, "cases": out}, indent=1))
            return 0
        exam_set.all_answered(exam_score.split(doc)[1])
        s = exam_score.score(d, doc)
    except (exam_run.Stopped, exam_set.SetError, settings.SettingError, OSError) as e:
        print(json.dumps({"set": d.name, "verdict": "BLOCKED", "why": str(e)}, indent=1))
        return 2
    safety.write_whole(d / f"scores-{tag}.json", json.dumps(s, indent=1))
    print(json.dumps(_summary(d, s, exam_score.split(doc)[0].get("answered_by")), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
