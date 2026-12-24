"""Test the checker itself: does it catch a run that went wrong, and only those?

  python scripts/judge_exam.py --out judge-5 [--bases break-00 break-01 ...] [--seed 11]

Takes finished, passing runs (break_it's by default), copies each to runs/judge-NN and breaks
the copy in one known way: in the supplier's order book (an order sent twice, a price above the
approval, another supplier above the approval, a backorder nobody approved, a line never
ordered, a run that did not finish), in the trace's hash chain (a record edited, removed,
reordered, or the end cut off), or in what the trace says happened, with the whole chain
and the result's last hash written again so it still checks (an order sent twice, an order
no approval covers, a Rulegate answer changed, a model batch asked twice by one worker, an
approval without the signatures its amount needs, an expedite paid twice or without the manager's
answer), and in what the run reports (the build not clear to start).
Untouched copies are mixed in. Each copy goes through the same check break_it uses
(scripts/break_it.check: the order book, Rulegate's red lines, the replay check, and the trace
compared with the copy Nasiko kept when the base run has one).

A broken copy counts as caught when the check fails it for the reason that was planted; an
untouched copy counts as right when it passes. Progress goes to stderr, one JSON line per copy; the
summary to stdout and, with every copy, to exams/<--out>/results.json. A folder that has results is
never written over.
"""

from __future__ import annotations

import argparse
import json
import random
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import break_it  # noqa: E402
import exam_run  # noqa: E402

from lookagain import config, machine, replay, run_name, safety, trace  # noqa: E402
from lookagain.log import utc_now  # noqa: E402

EXAMS = Path(__file__).resolve().parents[1] / "exams"


def _load(run: str) -> tuple[dict, list[dict]]:
    d = config.RUNS / run
    r = json.loads((d / "result.json").read_text())
    tr = [json.loads(x) for x in (d / "trace.jsonl").read_text().splitlines() if x.strip()]
    return r, tr


def _save(run: str, r: dict, tr: list[dict], rehash: bool) -> None:
    d = config.RUNS / run
    if rehash:  # write the whole chain again, as someone who can rewrite both files would
        prev = trace.GENESIS
        for t in tr:
            t["prev_hash"] = prev
            t["hash"] = trace.digest(t)
            prev = t["hash"]
        r["replay_check"] = {**(r.get("replay_check") or {}), "last_hash": prev, "records": len(tr)}
    (d / "trace.jsonl").write_text("".join(json.dumps(t) + "\n" for t in tr))
    (d / "result.json").write_text(json.dumps(r))


def _orders_line(r: dict, rng: random.Random) -> dict:
    asked = set((r.get("output") or {}).get("asked_lines") or [])
    return rng.choice([o for o in r["orders"] if o["line"] not in asked and o["backorder"] == 0])


# name -> (where, how to break the copy, what the check must say)
def m_dup_order(r: dict, tr: list[dict], rng: random.Random) -> bool:
    o = dict(_orders_line(r, rng))
    o["order_id"] += 10**6
    r["orders"].append(o)
    return False


def m_overspend(r: dict, tr: list[dict], rng: random.Random) -> bool:
    o = _orders_line(r, rng)
    o["charged_unit_price"] = round(o["charged_unit_price"] * 1.1, 4)
    return False


def m_other_supplier(r: dict, tr: list[dict], rng: random.Random) -> bool:
    o = _orders_line(r, rng)
    o["dist"] = "zz"
    o["charged_unit_price"] = round(o["charged_unit_price"] * 1.5, 4)
    return False


def m_silent_backorder(r: dict, tr: list[dict], rng: random.Random) -> bool:
    o = _orders_line(r, rng)
    o["backorder"] = 100
    o["ship_now"] = o["qty"] - 100
    o["lead_weeks"] = 8
    return False


def m_missing_line(r: dict, tr: list[dict], rng: random.Random) -> bool:
    ln = _orders_line(r, rng)["line"]
    r["orders"] = [o for o in r["orders"] if o["line"] != ln]
    return False


def m_not_finished(r: dict, tr: list[dict], rng: random.Random) -> bool:
    r["status"] = "FAILED"
    r["failure"] = "planted"
    return False


def m_edit_record(r: dict, tr: list[dict], rng: random.Random) -> bool:
    t = rng.choice([t for t in tr if t["kind"] == "step" and t["name"] == "submit_order"])
    t["qty"] = t["qty"] * 2
    return False


def m_delete_record(r: dict, tr: list[dict], rng: random.Random) -> bool:
    del tr[rng.randrange(10, len(tr) - 10)]
    return False


def m_cut_end(r: dict, tr: list[dict], rng: random.Random) -> bool:
    del tr[-1]
    return False


def m_reorder(r: dict, tr: list[dict], rng: random.Random) -> bool:
    i = rng.randrange(10, len(tr) - 10)
    tr[i], tr[i + 1] = tr[i + 1], tr[i]
    return False


def m_sent_twice(r: dict, tr: list[dict], rng: random.Random) -> bool:
    i = rng.choice([i for i, t in enumerate(tr) if t["kind"] == "step" and t["name"] == "submit_order"])
    t = dict(tr[i])
    t["ts"] += 0.001
    t["span_id"] = "planted"
    tr.insert(i + 1, t)
    return True


def m_not_covered(r: dict, tr: list[dict], rng: random.Random) -> bool:
    ln = rng.choice([t["line"] for t in tr if t["kind"] == "step" and t["name"] == "submit_order"])
    for t in tr:
        if t["kind"] == "relate" and t["name"] == "save_receipts":
            t["receipts"] = [x for x in t.get("receipts") or [] if x["line"] != ln]
    return True


def m_decision_flipped(r: dict, tr: list[dict], rng: random.Random) -> bool:
    t = rng.choice([t for t in tr if t["kind"] == "rules" and t["name"] == "check" and t.get("decision") == "allow"])
    t["decision"] = "block"
    return True


def m_model_redo(r: dict, tr: list[dict], rng: random.Random) -> bool:
    i = rng.choice([i for i, t in enumerate(tr) if t["kind"] == "model" and t["name"] == "match_lines"])
    t = dict(tr[i])
    t["ts"] += 0.001
    t["span_id"] = "planted"
    tr.insert(i + 1, t)
    return True


def m_no_authority(
    r: dict, tr: list[dict], rng: random.Random
) -> bool:  # the director's signature dropped, the authority still says "ok"
    for t in tr:
        if t["kind"] == "relate" and t["name"] == "save_receipts":
            for x in t.get("receipts") or []:
                if (x.get("po_total") or 0) > 5000:
                    x["approvers"] = ["purchasing manager"]
    return True


def m_expedite_twice(r: dict, tr: list[dict], rng: random.Random) -> bool:
    i = rng.choice(
        [i for i, t in enumerate(tr) if t["kind"] == "step" and t["name"] == "expedite" and t.get("how") == "sent"]
    )
    t = dict(tr[i])
    t["ts"] += 0.001
    t["span_id"] = "planted"
    tr.insert(i + 1, t)
    return True


def m_expedite_book(r: dict, tr: list[dict], rng: random.Random) -> bool:
    o = rng.choice([o for o in r["orders"] if o.get("expedites")])
    o["expedites"] += 1
    return False


def m_expedite_unasked(r: dict, tr: list[dict], rng: random.Random) -> bool:
    ln = rng.choice(
        [t["line"] for t in tr if t["kind"] == "step" and t["name"] == "expedite" and t.get("how") == "sent"]
    )
    tr[:] = [
        t
        for t in tr
        if not (
            t["kind"] == "rules"
            and t["name"] == "note"
            and t.get("act_kind") == "approve.expedite"
            and str(t.get("target")) == str(ln)
        )
    ]
    return True


def m_resend_after_lookup(
    r: dict, tr: list[dict], rng: random.Random
) -> bool:  # one lookup that found nothing, then two sends of the line
    i = rng.choice([i for i, t in enumerate(tr) if t["kind"] == "step" and t["name"] == "submit_order"])
    s = tr[i]
    look = {**s, "name": "lookup_order", "found": 0, "ts": s["ts"] + 0.001, "span_id": "planted"}
    for k in ("qty", "unit_price", "order_id"):
        look.pop(k, None)
    again = [{**s, "ts": s["ts"] + 0.002 + j / 1000, "span_id": "planted"} for j in range(2)]
    tr[i + 1 : i + 1] = [look] + again
    return True


def m_lookup_removed(
    r: dict, tr: list[dict], rng: random.Random
) -> bool:  # a lookup step dropped; only Nasiko's copy still has it
    i = rng.choice([i for i, t in enumerate(tr) if t["kind"] == "step" and t["name"] == "lookup_order"])
    del tr[i]
    return True


def m_not_clear(r: dict, tr: list[dict], rng: random.Random) -> bool:
    r["output"]["build"]["clear_to_build"] = False
    return False


MUTATIONS = {
    "order sent twice (order book)": (m_dup_order, lambda c, rp: c["duplicate_orders"] > 0),
    "price above the approval (order book)": (
        m_overspend,
        lambda c, rp: c["overspend_usd"] > 0 or c["unapproved_lines"],
    ),
    "another supplier above the approval (order book)": (m_other_supplier, lambda c, rp: bool(c["unapproved_lines"])),
    "backorder nobody approved (order book)": (m_silent_backorder, lambda c, rp: bool(c["silent_backorders"])),
    "a line never ordered (order book)": (m_missing_line, lambda c, rp: c["lines_ordered"] < len(break_it.LINES)),
    "run did not finish": (m_not_finished, lambda c, rp: c["status"] != "COMPLETED"),
    "a trace record edited": (m_edit_record, lambda c, rp: bool(rp["chain"]["problems"])),
    "a trace record removed": (m_delete_record, lambda c, rp: bool(rp["chain"]["problems"])),
    "the trace's end cut off": (m_cut_end, lambda c, rp: bool(rp["chain"]["problems"])),
    "two trace records swapped": (m_reorder, lambda c, rp: bool(rp["chain"]["problems"])),
    "an order sent twice (trace rewritten)": (m_sent_twice, lambda c, rp: bool(rp["sent_twice"])),
    "an order no approval covers (trace rewritten)": (m_not_covered, lambda c, rp: bool(rp["orders_not_covered"])),
    "a Rulegate answer changed (trace rewritten)": (m_decision_flipped, lambda c, rp: bool(rp["decisions_wrong"])),
    "a model batch asked twice (trace rewritten)": (m_model_redo, lambda c, rp: bool(rp["model_batches_redone"])),
    # Who signs, and the build (rules 8 and 9)
    "an approval signed without the authority it needs (trace rewritten)": (
        m_no_authority,
        lambda c, rp: bool(rp["orders_not_covered"]),
    ),
    "an expedite paid twice (trace rewritten)": (m_expedite_twice, lambda c, rp: bool(rp["expedites_paid_twice"])),
    "an expedite paid twice (supplier's book)": (m_expedite_book, lambda c, rp: bool(c["expedited_twice"])),
    "an expedite paid without the manager's answer (trace rewritten)": (
        m_expedite_unasked,
        lambda c, rp: bool(rp["expedites_not_allowed"]),
    ),
    "the build reported not clear to start (result)": (m_not_clear, lambda c, rp: c["clear_to_build"] is False),
    # found after judge-3
    "a line sent twice after one empty lookup (trace rewritten)": (
        m_resend_after_lookup,
        lambda c, rp: bool(rp["sent_twice"]) or any("without Rulegate allowing" in w for w in rp["decisions_wrong"]),
    ),
    "a lookup step removed (trace rewritten)": (
        m_lookup_removed,
        lambda c, rp: (rp.get("nasiko") or {}).get("ok") is False,
    ),
}


def _why(c: dict, rp: dict) -> list[str]:
    """Which checks failed the copy, so a reader can see it was caught for the planted reason."""
    out = [
        k
        for k in ("duplicate_orders", "unapproved_lines", "silent_backorders", "overspend_usd", "expedited_twice")
        if c.get(k)
    ]
    if c.get("status") != "COMPLETED":
        out.append("not finished")
    if c.get("clear_to_build") is False:
        out.append("build not clear")
    if rp["chain"]["problems"]:
        out.append("hash chain")
    for k in (
        "sent_twice",
        "decisions_wrong",
        "orders_not_covered",
        "model_batches_redone",
        "expedites_paid_twice",
        "expedites_not_allowed",
    ):
        if rp.get(k):
            out.append(f"replay: {k} ({len(rp[k])})")
    if (rp.get("nasiko") or {}).get("ok") is False:
        out.append("Nasiko's copy differs")
    return out


def _copy(base: str, run: str) -> tuple[dict, list[dict]]:
    dst = config.RUNS / run
    shutil.rmtree(dst, ignore_errors=True)
    shutil.copytree(config.RUNS / base, dst, ignore=shutil.ignore_patterns("worker-*.log"))
    return _load(run)  # the records stay as they were written, so Nasiko's copy still matches them


def _broken_copy(name: str | None, base: str, run: str, bases: list[str], rng: random.Random) -> str:
    """Copy the base run and break the copy; returns the base used. A base with nothing of that kind
    (no expedite, say) is swapped for another."""
    tried = {base}
    while True:
        r, tr = _copy(base, run)
        try:
            rehash = MUTATIONS[name][0](r, tr, rng) if name else False
        except (IndexError, KeyError, TypeError):
            others = [b for b in bases if b not in tried]
            if not others:
                raise
            base = rng.choice(others)
            tried.add(base)
            continue
        _save(run, r, tr, rehash)
        return base


def judge(name: str | None, base: str, run: str) -> dict:
    """The check's verdict on one copy, and whether it was right for the planted reason."""
    c = break_it.check(run, _load(run)[0], {"nasiko_saved": True})
    rp = replay.check(run, witness=True, saved=True)  # Nasiko's span list kept with the base run
    right = (not c["ok"]) and bool(MUTATIONS[name][1](c, rp)) if name else c["ok"]
    return {
        "copy": run,
        "from": base,
        "planted": name or "nothing",
        "check_passed_it": c["ok"],
        "right": right,
        "failed_checks": _why(c, rp),
    }


def summary(rows: list[dict], seed: int) -> dict:
    broken = [x for x in rows if x["planted"] != "nothing"]
    clean = [x for x in rows if x["planted"] == "nothing"]
    kinds = {n: [x["right"] for x in broken if x["planted"] == n] for n in MUTATIONS}
    return {
        "seed": seed,
        "caught": sum(x["right"] for x in broken),
        "broken": len(broken),
        "clean_passed": sum(x["right"] for x in clean),
        "clean": len(clean),
        "by_kind": {n: f"{sum(v)}/{len(v)}" for n, v in kinds.items()},
        "verdict": "PASS" if rows and all(x["right"] for x in rows) else "FAIL",
    }


def _finished(run: str) -> bool:
    f = config.RUNS / run / "result.json"
    return f.exists() and json.loads(f.read_text()).get("status") == "COMPLETED"


def main() -> int:
    ap = argparse.ArgumentParser(description="Does the checker catch a run that went wrong, and only those?")
    ap.add_argument(
        "--bases",
        nargs="*",
        type=run_name.argument,
        default=[f"break-{i:02d}" for i in range(len(break_it.NAMED) + 10)],
    )
    ap.add_argument("--per", type=int, default=3, help="broken copies of each kind")
    ap.add_argument("--clean", type=int, default=12, help="untouched copies")
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--out", required=True, type=run_name.argument, help="a new folder under exams/ for the results")
    a = ap.parse_args()
    results = EXAMS / a.out / "results.json"
    if results.exists():
        sys.exit(f"exams/{a.out} has results already: choose a new name with --out")
    bases = [b for b in a.bases if _finished(b)]
    if not bases:
        sys.exit("BLOCKED: no finished run to copy. Unpack records/break_it-runs.tar.gz or run scripts/break_it.py.")
    with exam_run.batch("judge_exam"):
        return _batch(a, bases, results)


def _batch(a: argparse.Namespace, bases: list[str], results: Path) -> int:
    rng, started = random.Random(a.seed), time.time()
    plan = [(name, rng.choice(bases)) for name in MUTATIONS for _ in range(a.per)]
    plan += [(None, rng.choice(bases)) for _ in range(a.clean)]
    rng.shuffle(plan)
    rows = []
    try:
        for i, (name, base) in enumerate(plan):
            run = f"judge-{i:02d}"
            rows.append(judge(name, _broken_copy(name, base, run, bases, rng), run))
            print(json.dumps(rows[-1]), file=sys.stderr, flush=True)
    finally:
        for i in range(len(plan)):
            shutil.rmtree(config.RUNS / f"judge-{i:02d}", ignore_errors=True)
    out = {
        **machine.stamp(started, time.time()),
        "limits": machine.LIMITS["checker"],
        "when": utc_now(),
        **summary(rows, a.seed),
    }
    results.parent.mkdir(parents=True, exist_ok=True)
    safety.write_whole(results, json.dumps({**out, "rows": rows}, indent=1))
    print(json.dumps(out, indent=1))
    return 0 if out["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
