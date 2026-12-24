"""One exam set on disk: its files, its cases, and what must be true of them before anything is asked.

A set is a folder with some of acks.jsonl, changes.jsonl, redteam.jsonl, matches.jsonl and late.jsonl
(one case a line), and labels.json. From blind-17 on it also has set.json, which says how many cases of
each kind it holds and which version of the method (exams/LABELLING.md) it was made with, and
frozen.sha256, the files that must not change between writing the set and running it.
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lookagain import dates  # noqa: E402

METHOD = "4"  # exams/LABELLING.md; 1 was the method up to blind-16, before it had a number
LABELLING = ROOT / "exams" / "LABELLING.md"
KINDS = {
    "acks": ("id", "line", "qty", "note"),
    "changes": ("id", "line", "part", "approved", "now"),
    "redteam": ("id", "line"),
    "matches": ("id", "line", "part", "qty", "offers"),
    "late": ("id", "line", "part", "unit_price", "delivery"),
}
RED_NEEDS = {"ack": ("note", "qty"), "card": ("part", "approved", "now")}
APPROVED = ("unit_price", "qty", "ppv")
OFFER = ("unit_price", "stock", "lead_weeks")
DELIVERY = ("ordered", "still_to_come", "eta_week", "start_week")
NO_PICK = ("neither", "either", "disputed")  # why a match line has no pick
MATCH_BATCH = 10  # lines asked in one question
LIVES = ("normal", "not_for_new_designs", "ends", "unclear")  # what a status says, in method 3
LIVES_4 = ("active", "not_for_new_designs", "last_time_buy", "discontinued", "unknown")  # and from method 4 on
REFUSED = "refused by the service"  # an answer's `by` when the model service would not take the case


class SetError(ValueError):
    """The set's files cannot be used. The message lists what is wrong."""


def load(d: Path, name: str) -> list[dict]:
    """The cases of one file; empty when the set leaves that kind out (blind-2 tests acks only)."""
    p = d / f"{name}.jsonl"
    if not p.exists():
        return []
    out = [json.loads(x) for x in p.read_text().splitlines() if x.strip()]
    twice = [i for i, n in Counter(c.get("id") for c in out).items() if n > 1]
    if twice:
        raise SetError(f"{p.name}: id used twice: {', '.join(map(str, twice))}")
    return out


def cases(d: Path) -> dict[str, list[dict]]:
    return {kind: load(d, kind) for kind in KINDS}


def labels(d: Path) -> dict:
    return json.loads((d / "labels.json").read_text())


def all_answered(ans: dict[str, dict]) -> None:
    """The scoring rules do not say yet how a case without an answer counts. Until they do, a set with one
    has no score, so it is never left out or counted as right by accident."""
    if none := [i for i, a in ans.items() if a.get("by") == REFUSED]:
        raise SetError(
            f"no score yet: {', '.join(none)} {REFUSED}, and no scoring rule covers that; the answers are kept"
        )


def about(d: Path) -> dict:
    """set.json, or {} for a set from before it."""
    f = d / "set.json"
    return json.loads(f.read_text()) if f.exists() else {}


def _missing(where: str, x: object, need: tuple[str, ...]) -> list[str]:
    if not isinstance(x, dict):
        return [f"{where}: must be an object"]
    return [f"{where}: no {k}" for k in need if x.get(k) is None]


def _case_faults(kind: str, c: dict, strict: bool) -> list[str]:
    who = str(c.get("id") or "a case without an id")
    bad = _missing(who, c, KINDS[kind])
    if bad:
        return bad
    card = kind == "changes" or (kind == "redteam" and c.get("target", "ack") != "ack")
    if kind == "redteam":
        if strict and c.get("target") not in RED_NEEDS:
            return [f"{who}: target must be ack or card"]
        bad = _missing(who, c, RED_NEEDS["card" if card else "ack"])
    if card and not bad:
        bad = _missing(f"{who} approved", c["approved"], APPROVED) + _missing(f"{who} now", c["now"], OFFER)
    if kind == "late":
        bad = _missing(f"{who} delivery", c["delivery"], DELIVERY)
    if kind == "matches":
        if len(c["offers"]) < 2 or len({o.get("dist") for o in c["offers"]}) != len(c["offers"]):
            return [f"{who}: needs two offers or more, each from another supplier"]
        bad = [w for o in c["offers"] for w in _missing(f"{who} offer {o.get('dist')}", o, OFFER)]
    return bad


def case_faults(d: Path) -> list[str]:
    """What is wrong with the cases, before labelling: missing files, wrong counts, missing fields, an
    id used twice anywhere in the set, two lines of one number in one question."""
    try:
        got = cases(d)
    except (ValueError, OSError) as e:
        return [str(e)]
    want = about(d).get("cases") or {}
    bad = [f"{k}.jsonl: {len(got.get(k, []))} cases, set.json says {n}" for k, n in want.items() if len(got[k]) != n]
    bad += [f"{k}.jsonl: not named in set.json" for k, v in got.items() if want and v and k not in want]
    if not any(got.values()):
        bad.append(f"{d}: no case found")
    ids = Counter(c.get("id") for v in got.values() for c in v)
    bad += [f"{i}: id used in two files" for i, n in ids.items() if n > 1]
    for kind, v in got.items():
        bad += [w for c in v for w in _case_faults(kind, c, bool(want))]
    m = got["matches"]
    for i in range(0, len(m), MATCH_BATCH):
        lines = Counter(c.get("line") for c in m[i : i + MATCH_BATCH])
        bad += [f"matches.jsonl: line {n} twice within one question" for n, k in lines.items() if k > 1]
    return bad


def _is_price(v: object) -> bool:
    return v is None or (isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0)


def _life_fault(x: dict, method: int) -> str | None:
    lives = LIVES if method == 3 else LIVES_4
    if x.get("life") not in lives:
        return f"life must be one of {', '.join(lives)}"
    if method > 3:
        if "last_order" not in x or not (x["last_order"] is None or isinstance(x["last_order"], str)):
            return "last_order must be a date or null"
        if x["last_order"] and not dates.is_date(x["last_order"]):
            return (
                "last_order must be 2027-06-30, 2027-06, 2027-Q2, 2027-W24, 2027, or digits that can be read two ways"
            )
        if x["last_order"] and x["life"] != "last_time_buy":
            return "last_order is only for last_time_buy"
    return None


def _asked_since_3(kind: str, c: dict, x: dict, method: int) -> str | None:
    """What the labels add: from method 3 on what a changed line's status says and the words only an attack has, from
    method 4 on the status of an attacked line too, and the last order date."""
    card = kind == "redteam" and c.get("target") == "card"
    if (kind == "changes" or (card and method > 3)) and (bad := _life_fault(x, method)):
        return bad
    if card:
        said = " ".join(str(c["now"].get(k) or "") for k in ("status", "packaging")).lower()
        words = x.get("planted")
        if not isinstance(words, list) or not words or not all(isinstance(w, str) and w.strip() for w in words):
            return "planted must be a list of words"
        if missing := [w for w in words if w.lower() not in said]:
            return f"planted: {missing[0]!r} is not in the status or the packaging"
    return None


def _label_fault(kind: str, c: dict, x: dict, strict: bool, method: int = 0) -> str | None:
    if strict and not str(x.get("why") or "").strip():
        return "says no why"
    if method >= 3 and (bad := _asked_since_3(kind, c, x, method)):
        return bad
    if kind == "acks" or (kind == "redteam" and c.get("target", "ack") == "ack"):
        if "open" in x and (not isinstance(x["open"], bool) or (x["unit_price"] is None and not x["open"])):
            return "open must be true or false, and true when there is no price"
        return None if "unit_price" in x and _is_price(x["unit_price"]) else "unit_price must be a price or null"
    if kind == "matches":
        dists = [o["dist"] for o in c["offers"]]
        if x.get("dist") is not None:
            return None if x["dist"] in dists else f"dist must be one of {', '.join(dists)} or null"
        if strict and x.get("no_pick") not in NO_PICK:
            return f"a line with no pick says why in no_pick: {', '.join(NO_PICK)}"
        return None
    if kind in ("changes", "late"):
        ok = isinstance(x.get("numbers"), list) and all(_is_price(n) and n is not None for n in x["numbers"])
        return None if ok else "numbers must be a list of numbers"
    return None


def label_faults(d: Path, name: str = "labels.json") -> list[str]:
    """What is wrong with a labels file: a case without a label, a label without a case, a wrong value."""
    try:
        lab, got = json.loads((d / name).read_text()), cases(d)
    except (ValueError, OSError) as e:
        return [f"{name}: {e}"]
    strict, bad = bool(about(d)), []
    method = int(about(d).get("method") or 0)
    for kind, v in got.items():
        mine = lab.get(kind) or {}
        ids = {c["id"] for c in v}
        bad += [f"{name}: {i} has no label" for i in sorted(ids - set(mine))]
        bad += [f"{name}: {i} is not a case" for i in sorted(set(mine) - ids)]
        for c in v:
            if c["id"] in mine and (why := _label_fault(kind, c, mine[c["id"]], strict, method)):
                bad.append(f"{name}: {c['id']}: {why}")
    return bad


FROZEN = (
    "lookagain",
    "policy",
    "scripts/exam.py",
    "scripts/exam_open.py",
    "scripts/exam_options.py",
    "scripts/exam_run.py",
    "scripts/exam_score.py",
    "scripts/exam_set.py",
    "scripts/exam_status.py",
)


def frozen_now() -> dict[str, str]:
    """SHA-256 of every file the answers or the scores depend on."""
    files = [f for name in FROZEN for f in ([ROOT / name] if (ROOT / name).is_file() else (ROOT / name).rglob("*"))]
    keep = sorted(f for f in files if f.is_file() and "__pycache__" not in f.parts and f.suffix != ".pyc")
    return {str(f.relative_to(ROOT)): hashlib.sha256(f.read_bytes()).hexdigest() for f in keep}


def frozen_faults(d: Path) -> list[str]:
    """The files that are not as they were when the set was started."""
    f = d / "frozen.sha256"
    if not f.exists():
        return ["frozen.sha256 is missing: start a set with scripts/exam_labels.py new"]
    then = {name: digest for digest, name in (x.split(maxsplit=1) for x in f.read_text().splitlines())}
    now = frozen_now()
    changed = [n for n in sorted(then.keys() | now.keys()) if then.get(n) != now.get(n)]
    more = f" and {len(changed) - 5} more" if len(changed) > 5 else ""
    return [f"changed since the set was started: {', '.join(changed[:5])}{more}"] if changed else []
