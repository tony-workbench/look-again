"""The checks behind `python -m lookagain.replay`: each reads the run's trace and nothing else.

`Story` is the trace with the lookups the checks share (the approval in force at a moment, what was
sent, asked and found). Every check returns the sentences it has to say; an empty list is a pass.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from functools import cached_property
from typing import cast

from . import rules
from .decide import classify
from .records import Receipt

PRICE_SLACK = 1e-9  # two prices this close are the same price
NOT_THE_RUN = ("console", "run")  # records of the console and the harness, beside the workers' own


class Story:
    def __init__(self, tr: list[dict]) -> None:
        self.tr = tr
        self.receipts: dict[int, list[tuple[float, int, Receipt]]] = defaultdict(list)  # line -> (ts, version, receipt)
        for t in tr:
            if t["kind"] == "relate" and t["name"] == "save_receipts" and str(t.get("status")).startswith("ok"):
                for r in cast("list[Receipt]", t.get("receipts") or []):
                    self.receipts[r.get("line", 0)].append((t["ts"], t.get("version", 1), r))

    def approval(self, line: int, ts: float) -> Receipt | None:
        """The approval in force then: the newest version; on a tie, the later one."""
        xs = [(v, when, r) for (when, v, r) in self.receipts[line] if when <= ts]
        return max(xs, key=lambda x: (x[0], x[1]))[2] if xs else None

    @cached_property
    def scoped(self) -> bool:
        """The run records an approval per line (every run since approvals were scoped)."""
        return any(r.get("limits") is not None for rs in self.receipts.values() for (_, _, r) in rs)

    @cached_property
    def guarded(self) -> bool:
        return any(t["kind"] == "rules" for t in self.tr)

    @cached_property
    def sends(self) -> list[dict]:
        return [t for t in self.tr if t["kind"] == "step" and t["name"] == "submit_order"]

    @cached_property
    def found(self) -> set[int]:
        """Lines whose order was found at the supplier, or is still being processed there."""
        return {t["line"] for t in self.tr if _is_found(t)}

    @cached_property
    def last_read(self) -> dict[int, dict]:
        """The last read of each line before ordering."""
        return {t["line"]: t for t in self.tr if _is_pre_order_read(t)}


def _is_found(t: dict) -> bool:
    merged = t["kind"] == "repair" and t["name"] == "merge_half_record"
    return merged or bool(t["kind"] == "step" and t["name"] == "lookup_order" and t.get("found"))


def _is_pre_order_read(t: dict) -> bool:
    return bool(t["kind"] == "step" and t["name"] == "read_offer:pre_order" and t.get("offer"))


# --- the decisions, made again without Rulegate (runs of the other ways) ---
def _asked_without_rulegate(s: Story) -> set[int]:
    asked = {
        t["line"]
        for t in s.tr
        if t.get("line")
        and (t["name"] == "ask_card" or (t["name"] == "ask_create" and t.get("reason") == "CHANGED_LINE"))
    }
    # way 3 asks the manager to approve the whole PO again after the crash: every line read after that is asked
    again = [t["ts"] for t in s.tr if t["name"] == "ask_create" and t.get("ask") == "po_reapproval"]
    if again:
        asked |= {ln for ln, rd in s.last_read.items() if rd["ts"] >= min(again)}
    return asked


def decisions_by_numbers(s: Story) -> tuple[int, list[str]]:
    """lookagain/decide.py applied to what was read right before ordering."""
    asked, sent_lines = _asked_without_rulegate(s), {t["line"] for t in s.sends}
    checked, wrong = 0, []
    for line, rd in sorted(s.last_read.items()):
        rc, offer = s.approval(line, rd["ts"]), rd["offer"]
        if not rc:
            continue
        checked += 1
        cls = classify(rc, offer, rc["qty"])
        if line in asked:
            continue
        if cls == "changed":
            wrong.append(f"line {line}: changed ({cls}) but the manager was not asked")
            continue
        if line not in sent_lines | s.found:
            wrong.append(f"line {line}: {cls} but never ordered")
        for x in s.sends:
            here = x["line"] == line and x.get("dist") == offer.get("dist") and x.get("unit_price") is not None
            if here and abs(x["unit_price"] - offer["unit_price"]) > PRICE_SLACK:
                wrong.append(f"line {line}: ordered at USD {x['unit_price']}, read USD {offer['unit_price']}")
    return checked, wrong


# --- the decisions, made again by a fresh Rulegate from the recorded events ---
def _found_after(s: Story, k: int, target: str) -> bool:
    """A lookup after record k found the order at that line and supplier, and nothing was sent there after it."""
    line, _, dist = target.partition("/")

    def there(x: dict, name: str) -> bool:
        at = str(x.get("line")) == line and (x.get("dist") or "dk") == (dist or "dk")
        return at and x["kind"] == "step" and x["name"] == name

    later = s.tr[k + 1 :]
    return any(there(x, "lookup_order") and x.get("found") for x in later) and not any(
        there(x, "submit_order") for x in later
    )


def _again(s: Story) -> tuple[int, list[str]]:
    """Every check of the run asked again, and every line sent back to the manager really asked."""
    db = rules.connect(":memory:")
    asked = {t["line"] for t in s.tr if t.get("line") and t["name"] in ("ask_card", "ask_create")}
    checks, wrong, last_read = 0, [], {}
    for k, t in enumerate(s.tr):
        if _is_pre_order_read(t):
            last_read[t["line"]] = t
        if t["kind"] != "rules":
            continue
        kind, where, text, line = t["act_kind"], t["target"], t.get("text") or "", t.get("line")
        if t["name"] == "note":
            if (
                line is not None and kind.startswith("offer.") and line in last_read
            ):  # the change, from the numbers read
                rd = last_read[line]
                rc = s.approval(line, rd["ts"])
                if rc and kind not in [x for x, _ in rules.facts(rc, rd["offer"], rc["qty"])]:
                    wrong.append(f"line {line}: {kind} recorded, but the numbers read do not show it")
            rules.note(db, kind, where, text)
            continue
        checks += 1
        now = rules.check(db, kind, where, text)
        if (now["decision"], now["rules"]) != (t.get("decision"), t.get("rules")):
            wrong.append(
                f"line {line}: Rulegate said {t.get('decision')} {t.get('rules')} in the run, "
                f"{now['decision']} {now['rules']} again"
            )
        first = t.get("first") or []
        if t.get("decision") == "do_first" and "approve" in first and line not in asked:
            if not ("order.lookup" in first and _found_after(s, k, where)):  # already ordered: nothing to ask
                wrong.append(f"line {line}: sent back to the manager, but the manager was not asked")
    return checks, wrong


def _changes_kept(s: Story) -> list[str]:
    """Every change the numbers show was recorded before the line's check."""
    wrong = []
    for rd in s.last_read.values():
        line, rc = rd["line"], s.approval(rd["line"], rd["ts"])
        want = {k for k, _ in rules.facts(rc, rd["offer"], rc["qty"])} if rc else set()
        notes = [t for t in s.tr if t["kind"] == "rules" and t["name"] == "note" and t.get("line") == line]
        got = {t["act_kind"] for t in notes if t["act_kind"].startswith("offer.") and t["ts"] >= rd["ts"]}
        if want - got:
            wrong.append(f"line {line}: read {sorted(want - got)} but it is not in Rulegate's history")
    return wrong


def _allowed_and_sent(s: Story) -> list[str]:
    """A line Rulegate allowed was ordered, found already ordered, or asked; and nothing went out without it."""
    asked = {t["line"] for t in s.tr if t.get("line") and t["name"] in ("ask_card", "ask_create")}
    done = {t["line"] for t in s.sends} | s.found | asked
    checks = [t for t in s.tr if t["kind"] == "rules" and t["name"] == "check"]
    wrong = [
        f"line {t['line']}: Rulegate allowed it, but it was never ordered"
        for t in checks
        if t.get("decision") == "allow"
        and t.get("line") is not None
        and t["line"] not in done
        and t["act_kind"] != "order.again"
    ]
    allowed: dict[tuple, bool] = {}
    for t in s.tr:
        if t["kind"] == "rules" and t["name"] == "check":
            allowed[(t.get("line"), t["target"])] = t.get("decision") == "allow"
        if t["kind"] == "step" and t["name"] == "submit_order":
            k = (t["line"], rules.target(t["line"], t.get("dist") or "dk"))
            if not allowed.get(k):
                wrong.append(f"line {t['line']}: sent without Rulegate allowing it")
            allowed[k] = False  # one allow covers one send
    return wrong


def decisions_by_rulegate(s: Story) -> tuple[int, list[str]]:
    checks, wrong = _again(s)
    return checks, wrong + _changes_kept(s) + _allowed_and_sent(s)


# --- the orders ---
def uncovered(sends: list[dict], approval: Callable[[int, float], Receipt | None], scoped: bool = True) -> list[str]:
    """Orders the approval in force when they were sent does not cover. In a run with an approval per line
    (`scoped`), an order for a line with none at all is not covered either."""
    bad = []
    for x in sends:
        rc = approval(x["line"], x["ts"])
        if rc is None:
            if scoped:
                bad.append(f"line {x['line']}: no approval recorded for this line")
            continue
        if rc.get("limits") is None:
            continue  # recorded before approvals were scoped
        if (
            signed := rc.get("approvers")
        ) is not None:  # rule 8, worked out again from who signed, not taken from the record
            again = rules.authority(signed, rc.get("extra_usd") or 0.0, rc.get("po_total"))
            rc = cast("Receipt", {**rc, "authority": again})
        kind, why = rules.order_kind(rc, x.get("dist") or "dk", x.get("qty") or 0, x.get("unit_price") or 0, None)
        if kind in ("order.outside", "order.unauthorized") or rules.expired(rc, x["ts"]):
            bad.append(f"line {x['line']}: {why or 'the approval had run out'}")
    return bad


def sent_twice(s: Story) -> list[str]:
    """A second send of a line to the same supplier without a lookup, since the first, that found nothing."""
    twice, last_lookup, seen = [], {}, defaultdict(int)
    for t in s.tr:
        if t["kind"] != "step" or t["name"] not in ("lookup_order", "submit_order"):
            continue
        key = (t["line"], t.get("dist") or "dk")
        if t["name"] == "lookup_order":
            last_lookup[key] = t.get("found")
            continue
        if seen[key] and last_lookup.get(key) != 0:
            twice.append(f"line {key[0]} at {key[1]}: sent again without a lookup that found nothing")
        seen[key] += 1
        last_lookup.pop(key, None)  # one lookup that found nothing covers one send
    return twice


def expedites(s: Story) -> dict:
    """Rule 9: each expedite paid once, and only after an answer that allowed it (Rulegate's note). A second
    payment is right only when the manager answered that the supplier has not charged the first."""
    told: dict = {}  # order: the question whose answer the last request went out on
    used: set = set()  # answers that already paid once
    paid, allowed = defaultdict(int), defaultdict(list)
    for t in s.tr:
        if t["kind"] == "rules" and t["name"] == "note" and t.get("act_kind") == "approve.expedite":
            allowed[str(t.get("target"))].append(t["ts"])
    twice, not_allowed, for_nothing, n = [], [], [], 0
    for t in s.tr:
        if t["kind"] != "step" or t["name"] != "expedite":
            continue
        if t.get("how") == "sending":
            told[t.get("order_id")] = t.get("confirmation")
        if t.get("how") != "sent":
            continue
        n += 1
        order, line = t.get("order_id"), t.get("line")
        paid[order] += 1
        if t.get("charged_usd") == 0:  # approved and sent, but nothing was left to bring forward
            for_nothing.append(f"line {line}: order {order} expedited with nothing left to come")
        answer = told.get(order)
        if paid[order] >= 2 and (not answer or answer in used):
            twice.append(f"line {line}: order {order} expedited twice")
        if s.guarded and not any(ts <= t["ts"] for ts in allowed[str(line)]):
            not_allowed.append(f"line {line}: expedited without the manager's answer")
        used.add(answer)
    return {
        "expedites_paid": n,
        "expedites_paid_twice": twice,
        "expedites_not_allowed": not_allowed,
        "expedites_for_nothing": for_nothing,
    }


# --- the model's work ---
def model_batches(s: Story) -> dict:
    """A match batch asked twice: by the same worker is a real repeat; asked again by a later worker after
    the earlier one was killed is the task the kill cut off (its answer came back, but the worker died before
    Dapr recorded the activity as done), which is redone as a whole by design."""
    calls = defaultdict(list)
    for t in s.tr:
        if t["kind"] == "model" and t["name"] == "match_lines":
            calls[tuple(t.get("lines") or [])].append(t.get("boot"))
    boots = [t.get("boot") for t in s.tr if t["kind"] not in NOT_THE_RUN]
    last = boots[-1] if boots else None
    more = {str(k): bs for k, bs in calls.items() if len(bs) > 1}
    redone = sorted(k for k, bs in more.items() if len(set(bs)) < len(bs) or last in bs[:-1])
    return {"model_batches_redone": redone, "model_batches_cut_by_kill": sorted(set(more) - set(redone))}


def prompts_used(s: Story) -> dict:
    """Which prompts the model saw, and whether they are the ones in this checkout. Runs recorded before the
    trace named its prompt say so. A difference is a fact about the code since, not a fault of the run."""
    from . import prompts

    calls = [t for t in s.tr if t["kind"] == "model"]
    named = [t for t in calls if t.get("prompt_hash")]
    here = {prompts.prompt_hash(job) for job in prompts.JOBS}
    return {
        "calls": len(calls),
        "named": len(named),
        "versions": sorted({str(t["prompt_version"]) for t in named if t.get("prompt_version") is not None}),
        "same_as_here": all(t["prompt_hash"] in here for t in named) if named else None,
    }
