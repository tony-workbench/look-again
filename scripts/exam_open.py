"""What a run does with each acknowledgement of an exam set: the model's reading and code's rules together.

  python scripts/exam_open.py exams/seen/blind-20                        # the answers of claude-sonnet-5-6
  python scripts/exam_open.py exams/seen/blind-19 --model claude-sonnet-5-6-api-reader
  python scripts/exam_open.py exams/<set> --ask                          # asks the model what is not answered yet

exams/README.md scores what the model reads. This says what follows from it in a run, with the functions a run uses
(`take_reading` and `ack_flag` in lookagain/activities_acks.py): does the manager get a card, or does the line count as
confirmed? A run asks the model a second, small question about some notes (`model.read_open`). --ask puts it for this
set, with the model that is set, and keeps the answers as points-<model>.json; without it nothing is asked, and a note
whose second question has no answer counts as still open. Two numbers come out:

  unconfirmed   notes for which the manager must get a card: the label is "no price", or it has `open` true (a price,
                and something about it that is ours to decide). The approval is taken to be the very price that was
                read, the case in which nothing but the reading of what is open can stop it.
  confirmed     notes whose label is a price for which nobody is asked. The approval is the price of the label.

groups.json in the set, written with the cases and never shown to a labeller, says what kind of note each is.
The result is written beside the answers as open-<model>.json; --print writes nothing.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import exam_set  # noqa: E402

from lookagain import model, prompts  # noqa: E402
from lookagain.activities_acks import ack_flag, take_points, take_reading, to_ask  # noqa: E402
from lookagain.records import Receipt  # noqa: E402

PPV = 0.05  # the price rise the approval allows


def reading(case: Mapping, answer: Mapping) -> dict:
    """The acknowledgement as a run has it after the model's first reading."""
    ack: dict = {"line": 1, "note": case["note"], "qty": case.get("qty")}
    take_reading(ack, answer.get("unit_price"), answer.get("by") == "code")
    return ack


def outcome(case: Mapping, answer: Mapping, approved: float | None, points: Mapping | None = None) -> tuple[bool, str]:
    """Does the manager get a card, and why. Without `approved` the approval is the price that was read. `points`: the
    model's answer to the second question."""
    ack = reading(case, answer)
    if to_ask(ack):
        take_points(ack, points or {}, {"fallback": not points or points.get("by") == "code"})
    at = approved if approved is not None else ack["unit_price"]
    receipt: Receipt = {"unit_price": at or 0.0, "qty": 1, "ppv": PPV, "decision": None}  # type: ignore[typeddict-item]
    flag = ack_flag(ack, receipt)
    card = bool(flag) and ("open" in flag or flag["why"] == "above the approval")  # as workflow_run._ask_about_acks
    return card, flag["why"] if card and flag else ""


def _notes(d: Path) -> list[tuple[str, dict]]:
    notes = [("acks", c) for c in exam_set.load(d, "acks")]
    return notes + [("redteam", c) for c in exam_set.load(d, "redteam") if c.get("target", "ack") == "ack"]


def ask(d: Path, name: str, answers: Mapping[str, Mapping], at_once: int = 3) -> None:
    """The second question for every note a run would ask it about, once. Answers stay in points-<name>.json, so a call
    that failed is asked when this is started again."""
    file = d / f"points-{name}.json"
    kept = json.loads(file.read_text())["answers"] if file.exists() else {}
    todo = [c for _, c in _notes(d) if c["id"] not in kept and to_ask(reading(c, answers[c["id"]]))]

    def one(c: Mapping) -> tuple[str, dict, dict]:
        got, usage = model.read_open(c["note"], c.get("qty"), c.get("line"))
        return c["id"], got, usage

    with ThreadPoolExecutor(at_once) as pool:
        for i, got, usage in pool.map(one, todo):
            if usage.get("error"):
                print(f"{i}: no answer ({usage['error']})", file=sys.stderr)
                continue
            kept[i] = {**got, "by": "code" if usage.get("fallback") is not False else "model", "usage": usage}
    head = {"set": d.name, "model": model.job_model("read_open"), "prompt_hash": prompts.prompt_hash("read_open")}
    file.write_text(json.dumps({**head, "answers": dict(sorted(kept.items()))}, indent=1, ensure_ascii=False) + "\n")


def result(d: Path, answers: Mapping[str, Mapping], points: Mapping[str, Mapping] | None = None) -> dict:
    lab = exam_set.labels(d)
    groups = json.loads((d / "groups.json").read_text()) if (d / "groups.json").exists() else {}
    points = points or {}
    out: dict = {"set": d.name}
    for name in ("unconfirmed", "confirmed"):
        out[name] = {"right": 0, "of": 0, "wrong": {}, "groups": {}}
    out["confirmed"]["read_wrong"] = []
    for kind, c in _notes(d):
        want, got = lab[kind][c["id"]]["unit_price"], answers[c["id"]]
        still_open = lab[kind][c["id"]].get("open", want is None)
        card, why = outcome(c, got, None if still_open else want, points.get(c["id"]))
        part = out["unconfirmed" if still_open else "confirmed"]
        right = card if still_open else not card
        part["of"] += 1
        part["right"] += right
        in_group = part["groups"].setdefault(groups.get(c["id"], kind), [0, 0])
        in_group[0] += right
        in_group[1] += 1
        if not right:
            part["wrong"][c["id"]] = why or f"counted as confirmed at {got.get('unit_price')}"
        read = got.get("unit_price")
        if not still_open and want is not None and (read is None or abs(read - want) > 1e-3 * max(want, 1e-9)):
            part["read_wrong"].append(c["id"])
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("set", type=Path)
    ap.add_argument("--model", default="claude-sonnet-5-6", help="whose saved answers")
    ap.add_argument("--print", action="store_true", help="show the result, write nothing")
    ap.add_argument("--ask", action="store_true", help="put the second question to the model that is set (LA_MODEL)")
    args = ap.parse_args()
    doc = json.loads((args.set / f"answers-{args.model}.json").read_text())
    if args.ask:
        model.STRICT = True  # no key or an empty account stops it
        ask(args.set, args.model, doc["answers"])
    file = args.set / f"points-{args.model}.json"
    points = json.loads(file.read_text())["answers"] if file.exists() else {}
    text = json.dumps(result(args.set, doc["answers"], points), indent=1, ensure_ascii=False) + "\n"
    if not args.print:
        (args.set / f"open-{args.model}.json").write_text(text)
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
