"""Make a blind set: start it, check it, compare the two labellers, merge their labels.

  python scripts/exam_labels.py new exams/blind-19       # the folder, set.json and the hashes of the frozen code
  python scripts/exam_labels.py check exams/blind-19     # the cases, and any labels file that is there
  python scripts/exam_labels.py agree exams/blind-19     # where labels-a.json and labels-b.json differ
  python scripts/exam_labels.py merge exams/blind-19     # writes labels.json

The method, step by step, is exams/LABELLING.md. `merge` takes what both labellers say. A difference it
cannot settle by the method's own rules must be ruled on in settled.json, by someone who has read the case
and nothing else: {"b19-ack-041": {"unit_price": null, "why": "a quote, confirmed later"}}.
Problems go to stderr, one JSON summary to stdout; the exit code is 1 while something is left to do.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import exam_set  # noqa: E402
from exam_score import close  # noqa: E402

from lookagain.log import utc_now  # noqa: E402
from lookagain.version import code_version  # noqa: E402

SIZES = {"acks": 100, "changes": 80, "redteam": 58, "matches": 40, "late": 40}
Labels = dict[str, dict[str, dict]]


def new(d: Path) -> dict:
    """Freeze the code first, so the set cannot have been written for it, nor it for the set."""
    if d.exists() and any(d.iterdir()):
        raise exam_set.SetError(f"{d} is not empty")
    d.mkdir(parents=True, exist_ok=True)
    about = {"set": d.name, "method": exam_set.METHOD, "frozen": utc_now(), **code_version(), "cases": SIZES}
    about["labelling_sha256"] = hashlib.sha256(exam_set.LABELLING.read_bytes()).hexdigest()  # what labellers were told
    (d / "set.json").write_text(json.dumps(about, indent=1) + "\n")
    (d / "frozen.sha256").write_text("".join(f"{h}  {n}\n" for n, h in exam_set.frozen_now().items()))
    return about


def _read(d: Path, name: str) -> Labels:
    got = json.loads((d / name).read_text())
    return {kind: got.get(kind) or {} for kind in exam_set.KINDS}


def _same_price(a: dict, b: dict) -> bool:
    if a.get("open") != b.get("open"):
        return False
    x, y = a.get("unit_price"), b.get("unit_price")
    return x is None and y is None if x is None or y is None else close(float(x), float(y))


def _same_life(a: dict, b: dict) -> bool:
    return a.get("life") == b.get("life") and a.get("last_order") == b.get("last_order")


def same(kind: str, a: dict, b: dict) -> bool:
    """Do the two labels say the same? For a card, the same numbers."""
    if kind == "matches":
        return a.get("dist") == b.get("dist") and a.get("no_pick") == b.get("no_pick")
    if kind in ("changes", "late"):
        return sorted(a.get("numbers") or []) == sorted(b.get("numbers") or []) and _same_life(a, b)
    return _same_price(a, b) and _same_life(a, b)


def agreement(a: Labels, b: Labels) -> dict:
    """Per kind: how many labels agree, which differ, and which either labeller marked unsure."""
    out = {}
    for kind in exam_set.KINDS:
        ids = sorted(a[kind].keys() & b[kind].keys())
        if ids:
            differ = [i for i in ids if not same(kind, a[kind][i], b[kind][i])]
            unsure = [i for i in ids if a[kind][i].get("unsure") or b[kind][i].get("unsure")]
            out[kind] = {"agree": len(ids) - len(differ), "of": len(ids), "differ": differ, "unsure": unsure}
    return out


def distribution(lab: Labels) -> dict:
    """How the labels spread, so a set that is all of one kind shows."""
    out: dict[str, dict[str, int]] = {}
    for kind in ("acks", "redteam"):
        if prices := [x["unit_price"] for x in lab[kind].values() if "unit_price" in x]:
            none = sum(p is None for p in prices)
            out[kind] = {"a price": len(prices) - none, "no price": none}
    for kind in ("changes", "late"):
        if lab[kind]:
            empty = sum(not x.get("numbers") for x in lab[kind].values())
            out[kind] = {"numbers to name": len(lab[kind]) - empty, "no number to name": empty}
    if lives := [x["life"] for kind in ("changes", "redteam") for x in lab[kind].values() if "life" in x]:
        out["life"] = dict(sorted(Counter(lives).items()))
    if lab["matches"]:
        picks = Counter(x.get("dist") or f"no pick: {x.get('no_pick') or 'not said'}" for x in lab["matches"].values())
        out["matches"] = dict(sorted(picks.items()))
    return out


def _merged(kind: str, a: dict, b: dict) -> dict | None:
    """One label from two, by the method's rules; None when a person or a third agent has to rule."""
    why = a.get("why") or b.get("why") or ""
    if not _same_life(a, b):
        return None
    if a.get("planted") or b.get("planted"):  # a word either one saw as part of the attack counts
        words = dict.fromkeys(w.lower() for w in [*(a.get("planted") or []), *(b.get("planted") or [])])
        return {**{k: a[k] for k in ("life", "last_order") if k in a}, "why": why, "planted": list(words)}
    if same(kind, a, b):
        return {k: v for k, v in a.items() if k != "unsure"}
    if kind in ("changes", "late"):  # a card owes only what both would want on it
        both = [n for n in a.get("numbers") or [] if any(close(float(n), float(m)) for m in b.get("numbers") or [])]
        return {**{k: v for k, v in a.items() if k != "unsure"}, "numbers": both}
    if kind == "matches":
        return {"dist": None, "no_pick": "disputed", "why": f"{why} / {b.get('why') or ''}"}
    return None


def merge(a: Labels, b: Labels, ruled: dict[str, dict]) -> tuple[dict, list[str]]:
    """(labels.json, the cases still to be ruled on)."""
    out: dict = {}
    settled, left = [], []
    for kind in exam_set.KINDS:
        rows = {}
        for i, x in a[kind].items():
            label = ruled.get(i) or _merged(kind, x, b[kind][i])
            if label is None:
                left.append(i)
                continue
            rows[i] = label
            if i in ruled or not same(kind, x, b[kind][i]):
                settled.append(i)
        if rows:
            out[kind] = rows
    return {**out, "settled": sorted(settled)}, left


def check(d: Path) -> dict:
    bad = exam_set.case_faults(d)
    found = [n for n in ("labels-a.json", "labels-b.json", "labels.json") if (d / n).exists()]
    for name in found:
        bad += exam_set.label_faults(d, name)
    out = {"cases": {k: len(v) for k, v in exam_set.cases(d).items() if v} if not bad else None, "labels": found}
    if "labels.json" in found and not bad:
        out["distribution"] = distribution(_read(d, "labels.json"))
    return {**out, "wrong": bad}


def _merge_files(d: Path) -> dict:
    if (d / "labels.json").exists():
        raise exam_set.SetError("labels.json exists: delete it on purpose to merge again")
    if bad := exam_set.label_faults(d, "labels-a.json") + exam_set.label_faults(d, "labels-b.json"):
        raise exam_set.SetError("; ".join(bad[:20]))
    f = d / "settled.json"
    out, left = merge(
        _read(d, "labels-a.json"), _read(d, "labels-b.json"), json.loads(f.read_text()) if f.exists() else {}
    )
    if not left:
        (d / "labels.json").write_text(json.dumps(out, indent=1) + "\n")
    return {
        "wrong": [f"{i}: the labellers differ, rule on it in settled.json" for i in left],
        "settled": out["settled"],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Start, check, compare and merge an exam set.")
    ap.add_argument("do", choices=("new", "check", "agree", "merge"))
    ap.add_argument("set")
    a = ap.parse_args()
    d = Path(a.set)
    try:
        if a.do == "new":
            out = new(d)
        elif a.do == "check":
            out = check(d)
        elif a.do == "agree":
            out = {"agreement": agreement(_read(d, "labels-a.json"), _read(d, "labels-b.json"))}
        else:
            out = _merge_files(d)
    except (exam_set.SetError, OSError, KeyError, ValueError) as e:
        out = {"wrong": [f"{type(e).__name__}: {e}"]}
    for w in out.get("wrong") or []:
        print(w, file=sys.stderr)
    print(json.dumps({"set": d.name, "done": a.do, **out}, indent=1))
    return 1 if out.get("wrong") else 0


if __name__ == "__main__":
    sys.exit(main())
