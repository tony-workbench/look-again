"""What if a purchasing rule were gone? Make every Rulegate decision of a recorded run again without it,
and list the decisions that come out different.

    python -m lookagain.whatif s0-look_again                         # every rule, one line each
    python -m lookagain.whatif s0-look_again --without lookup-before-resend
    python -m lookagain.whatif s0-look_again --json

Like the replay check (lookagain/replay.py), this reads only the run's trace: a fresh Rulegate store in
memory gets the purchasing rules minus the one named, and the run's recorded events in their order,
and answers each recorded check again. No model, no supplier, no Relate server; about a second a rule.

It answers "what did this rule decide in this run", not "what would the run have done": after the
first flipped decision a real run would have gone another way (an order sent again, a manager not asked).
"""

from __future__ import annotations

import argparse
import json
import sys

from . import rules, run_name, trace

RULE_IDS = [r["id"] for r in rules.RULESET["rules"]]


def without(rule_ids: list[str]) -> dict:
    """The purchasing rules as data, minus these rules."""
    unknown = set(rule_ids) - set(RULE_IDS)
    if unknown:
        raise SystemExit(f"no such rule: {', '.join(sorted(unknown))} (rules: {', '.join(RULE_IDS)})")
    return {**rules.RULESET, "rules": [r for r in rules.RULESET["rules"] if r["id"] not in rule_ids]}


def decide_again(run: str, drop: list[str] | None = None) -> list[dict]:
    """Every recorded Rulegate check of the run, with what Rulegate answers again (without `drop`)."""
    db = rules.connect(":memory:", without(drop or []))
    out = []
    for t in trace.read(run):
        if t["kind"] != "rules":
            continue
        if t["name"] == "note":
            rules.note(db, t["act_kind"], t["target"], t.get("text") or "")
            continue
        again = rules.check(db, t["act_kind"], t["target"], t.get("text") or "")
        out.append(
            {
                "line": t.get("line"),
                "target": t["target"],
                "kind": t["act_kind"],
                "was": t.get("decision"),
                "was_first": t.get("first") or [],
                "was_rules": t.get("rules") or [],
                "was_guides": t.get("guides") or [],
                "now": again["decision"],
                "now_first": again["first"],
                "now_rules": again["rules"],
                "now_guides": again["guides"],
            }
        )
    return out


def say(decision: str, first: list[str]) -> str:
    return decision if decision in ("allow", "block") else "do first: " + ", ".join(first)


def flipped(run: str, rule: str) -> dict:
    """The decisions of `run` that come out different without `rule`, and the manager notes it alone added."""
    rows = decide_again(run, [rule])
    flips = [r for r in rows if (r["was"], r["was_first"]) != (r["now"], r["now_first"])]
    notes = [r for r in rows if rule in r["was_guides"] and rule not in r["now_guides"]]
    return {
        "rule": rule,
        "line_in_policy": rules.cite(rule)["line"],
        "text": rules.cite(rule)["text"],
        "checks": len(rows),
        "flipped": len(flips),
        "summary_notes_lost": len(notes),
        "flips": [
            {
                "line": r["line"],
                "target": r["target"],
                "kind": r["kind"],
                "was": say(r["was"], r["was_first"]),
                "now": say(r["now"], r["now_first"]),
            }
            for r in flips
        ],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("run", type=run_name.argument)
    ap.add_argument("--without", action="append", help="a rule id (default: each rule in turn)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if not trace.path(a.run).exists():
        sys.exit(f"no trace for {a.run}")
    res = [flipped(a.run, r) for r in (a.without or RULE_IDS)]
    if a.json:
        print(json.dumps(res, indent=1))
        return 0
    for r in res:
        extra = f", {r['summary_notes_lost']} notes to the manager lost" if r["summary_notes_lost"] else ""
        print(
            f"without {r['rule']} (purchasing.md line {r['line_in_policy']}): "
            f"{r['flipped']} of {r['checks']} decisions flip{extra}"
        )
        for f in r["flips"][:8]:
            print(f"   line {f['line']} {f['kind']} at {f['target']}: {f['was']} -> {f['now']}")
        if len(r["flips"]) > 8:
            print(f"   ... and {len(r['flips']) - 8} more")
    return 0


if __name__ == "__main__":
    sys.exit(main())
