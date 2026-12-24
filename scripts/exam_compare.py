"""Compare saved answers with each other. Asks nothing.

  python scripts/exam_compare.py trial exams/seen/blind-15 after-fix     # a trial beside the set's first answers
  python scripts/exam_compare.py matches exams/blind-16                  # who should pick the offer?

`trial` scores both answers with today's rules and says, per item, how many are right in each, which cases
were won and lost, how many cases got everything right, and what a call cost in tokens and seconds. A case
the trial did not ask is left out of both sides.

`matches` scores three ways of picking the supplier on the same lines: code alone (rule 7), the model alone
(an answer its check refused, or a line code filled in, counts as wrong) and the model with the plain rule behind
it. A run orders by none of the last two: there code picks, and the model words the reason.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping
from pathlib import Path
from statistics import median

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import exam_score  # noqa: E402
import exam_set  # noqa: E402

from lookagain import rules  # noqa: E402


def _calls(ans: Mapping[str, dict]) -> list[dict]:
    """One row per question asked: a batch of match lines is one."""
    return list({v.get("batch") or i: v for i, v in ans.items()}.values())


def cost(ans: Mapping[str, dict]) -> dict:
    rows = _calls(ans)

    def mean(field: str) -> float | None:
        known = [v["usage"][field] for v in rows if (v.get("usage") or {}).get(field) is not None]
        return round(sum(known) / len(known), 1) if known else None

    took = [v["s"] for v in rows if v.get("s") is not None]
    return {
        "questions": len(rows),
        "input_tokens_each": mean("input_tokens"),
        "output_tokens_each": mean("output_tokens"),
        "median_seconds": median(took) if took else None,
    }


def trial(d: Path, model: str, name: str) -> dict:
    """The first answers and the trial's, on the cases both have, by one and the same rules."""
    first, then = (
        exam_score.split(json.loads((d / f"answers-{t}.json").read_text()))[1] for t in (model, f"{model}-{name}")
    )
    both = first.keys() & then.keys()
    exam_set.all_answered({i: then[i] for i in both} | {i: first[i] for i in both if first[i].get("by")})
    sides = {}
    for side, ans in (("first", first), ("trial", then)):
        mine = {i: ans[i] for i in both}
        sides[side] = (mine, exam_score.score(d, mine, exam_score.SCORER))
    (a, sa), (b, sb) = sides["first"], sides["trial"]
    items = {}
    for item in (*exam_score.ITEMS, "every_item_of_a_case"):
        if sa[item]["of"]:
            was, now = set(sa[item]["wrong"]), set(sb[item]["wrong"])
            items[item] = {
                "first": f"{sa[item]['right']}/{sa[item]['of']}",
                "trial": f"{sb[item]['right']}/{sb[item]['of']}",
                "won": sorted(was - now),
                "lost": sorted(now - was),
            }
    return {"cases": len(both), "items": items, "cost": {"first": cost(a), "trial": cost(b)}}


def matches(d: Path, model: str) -> dict:
    """Three ways to pick the supplier, on the lines that have a label to score against."""
    lab = exam_set.labels(d)["matches"]
    _, ans = exam_score.split(json.loads((d / f"answers-{model}.json").read_text()))
    lines = [c for c in exam_set.load(d, "matches") if lab[c["id"]].get("dist") is not None]
    wrong: dict[str, list[str]] = {"code_only": [], "model_only": [], "model_then_rule": []}
    for c in lines:
        i, want = c["id"], lab[c["id"]]["dist"]
        if rules.pick_offer(c["offers"], c["qty"], exam_score.NEED_WEEKS)["dist"] != want:
            wrong["code_only"].append(i)
        right = ans[i].get("dist") == want
        if not right:
            wrong["model_then_rule"].append(i)
        if not right or ans[i]["usage"].get("fallback") or ans[i].get("by", "model") != "model":
            wrong["model_only"].append(i)
    n = len(lines)
    return {k: {"right": n - len(v), "of": n, "wrong": v} for k, v in wrong.items()}


def main() -> int:
    ap = argparse.ArgumentParser(description="Compare saved answers. Asks nothing.")
    ap.add_argument("what", choices=("trial", "matches"))
    ap.add_argument("set")
    ap.add_argument("name", nargs="?", help="the trial's name (exam.py --again)")
    ap.add_argument("--model", default="gemini-4-hydrogen")
    a = ap.parse_args()
    if (a.what == "trial") != bool(a.name):
        ap.error("trial needs a name; matches takes none")
    d = Path(a.set)
    try:
        out = trial(d, a.model, a.name) if a.what == "trial" else matches(d, a.model)
    except (OSError, exam_set.SetError) as e:
        sys.exit(f"nothing to compare: {e}")
    print(json.dumps({"set": d.name, **out}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
