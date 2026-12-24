"""Score what was made of a supplier's status, and what the manager's card then says and offers.

Used by exam_score.py. Asks nothing. The labels are in exams/LABELLING.md ("life"): sets of method 3 have four values
and no date, sets from method 4 on five values and the last order date.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping

SINCE = 3  # the first method whose labels have `life`
ENDS = ("ends", "last_time_buy", "discontinued")
ASKED = (*ENDS, "unclear", "unknown")  # labels whose line must not go out without a question
KIND_ASKS = ("ended", "unknown")
OLD = {"normal": ("normal",), "not_for_new_designs": ("nrnd",), "ends": ("ended",)}  # label: the kind it should be
_NOT = re.compile(  # "not being discontinued", "no longer an EOL part"
    r"\b(?:not|no|never|isn't|without)(?: [\w'-]+){0,3}? (?:discontinued|last[- ]time[- ]buy|end[- ]of[- ]life|obsolete|EOL|LTB)\b",
    re.I,
)
# How a card says that a part ends, or is not advised for new designs, in any of the usual words
SAYS_ENDS = re.compile(
    r"discontinu|last[- ]time[- ]buy|end[- ]of[- ]life|obsolete|no longer (?:made|sold)|\b(?:EOL|LTB)\b", re.I
)
SAYS_NRND = re.compile(r"not (?:recommended )?for new designs|\bNRND\b", re.I)
SAYS_OPEN = re.compile(r"not clear from the supplier's status|status[^.]*(?:not clear|unclear|unknown)", re.I)


def read_fault(a: Mapping, want: str) -> str | None:
    """Whether the status was read as the label has it. `ordered`: the line would go out without a question."""
    kind, read = a.get("life"), a.get("status_read") or {}
    got = read.get("value")
    if read.get("by") == "nobody":
        return f"label {want}: the model gave no answer that could be used, asked all the same"
    if want == "unknown" or want == "unclear":
        right = kind == "unknown"
    elif want in OLD and got is None:
        right = kind in OLD[want]
    else:
        right = got == want or (want in OLD and want != "not_for_new_designs" and kind in OLD[want])
    if right:
        return None
    asks = kind in KIND_ASKS
    said = f"label {want}, read as {got or kind}: "
    if want in ASKED:
        return said + ("asked all the same" if asks else "ordered without a question")
    return said + ("a needless question" if asks else "ordered, but shown wrongly")


def date_fault(a: Mapping, want: str | None) -> str | None:
    got = (a.get("status_read") or {}).get("last_order")
    return None if got == want else f"label {want or 'no date'}, read as {got or 'no date'}"


def card_fault(a: Mapping, want: str) -> str | None:
    """What follows on the card: the end of a part is named and waiting is not offered; a part not advised for new
    designs is shown as that; a status nobody could read is said to be unclear; an active part is never called ending."""
    text = _NOT.sub("", f"{a.get('title') or ''} {a.get('note') or ''}")
    options = _NOT.sub("", " ".join(o["text"] for o in a.get("options") or []))
    if want in ENDS:
        if not SAYS_ENDS.search(text):
            return "the card does not say that the part ends"
        waits = any(o["id"] == "wait" for o in a.get("options") or [])
        return "the card offers to wait for a part that ends" if waits else None
    if want == "not_for_new_designs":
        return None if SAYS_NRND.search(text) else "the card does not say it is not for new designs"
    if want in ("unknown", "unclear"):
        return None if SAYS_OPEN.search(text) else "the card does not say that the status is not clear"
    return "the card calls an active part ending" if SAYS_ENDS.search(f"{text} {options}") else None


def rows(i: str, a: Mapping, want: Mapping, method: int, red: bool) -> list[tuple[str, str, str | None]]:
    """(item, case, what is wrong) for one line whose label says what its status means."""
    if "life" not in want:
        return []
    out = [("red_life" if red else "life", i, read_fault(a, want["life"]))]
    dated = want.get("last_order") or (a.get("status_read") or {}).get("last_order")
    if method > SINCE and dated:  # a line without a date on either side says nothing about reading dates
        out.append(("last_order", i, date_fault(a, want.get("last_order"))))
    return [*out, ("life_card", i, card_fault(a, want["life"]))]


def by_reader(ans: Mapping[str, dict], wrong: Collection[str]) -> dict:
    """How many of the scored statuses are right, apart for those code read by itself, those the model read and those
    nobody could. A plain code is easy: the model's share is the one that says how free text is read."""
    out: dict[str, dict[str, int]] = {}
    for i, a in ans.items():
        if a.get("status_read"):
            row = out.setdefault(a["status_read"]["by"], {"right": 0, "of": 0})
            row["of"] += 1
            row["right"] += i not in wrong
    return dict(sorted(out.items()))
