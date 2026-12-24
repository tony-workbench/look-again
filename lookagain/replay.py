"""Check a run from its trace alone: no model, no supplier, no Relate.

  python -m lookagain.replay <run>          # e.g. s0-look_again; exit code 1 on any problem

1. The hash chain: every record's prev_hash is the hash of the record before it and its own
   hash matches its content, so an edited, removed, reordered or added line is found. A line
   cut short by a kill (SIGKILL while writing) is reported, not counted as tampering.
2. The decisions, made again. In a Look Again run every approval, change at the supplier, lookup
   and order went into Rulegate's history, and every decision is in the trace: a new Rulegate
   store in memory is given the same purchasing rules and the same events in the same order, and
   must answer every check the same way. The changes are worked out again from the numbers that
   were read (rules.facts), so a change left out of the history shows too. A line Rulegate sent
   back must have gone to the manager. Runs of the other ways have no Rulegate history; for them
   the rule in lookagain/decide.py is applied to what was read right before ordering.
3. Every order sent is covered by the approval in force when it was sent (supplier, pieces,
   unit price, not expired: rules.order_kind), and in a Look Again run Rulegate allowed it first.
4. Nothing sent twice: a second send of a line to the same supplier only after a lookup that
   found no order there.
5. No model work redone: each batch of lines was matched by the model once.
6. There was something to check: a trace with no records, no decisions, or no orders in a run whose
   result says COMPLETED is a problem, not a pass.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict

from . import config, run_name, trace
from . import replay_checks as checks
from .log import error_code, utc_now
from .replay_checks import uncovered as _uncovered


def chain(run: str) -> dict:
    p = trace.path(run)
    prev, n, cut, unhashed, problems, i = trace.GENESIS, 0, [], 0, [], 0
    for i, raw in enumerate(p.read_text().splitlines() if p.exists() else [], 1):
        if not raw.strip():
            continue
        try:
            rec = json.loads(raw)
        except ValueError:
            cut.append(i)
            continue
        n += 1
        if "hash" not in rec:
            unhashed += 1
            prev = trace.digest(rec)
            continue
        if rec.get("prev_hash") != prev:
            problems.append(f"line {i}: does not follow the line before it (removed, reordered or added)")
        if trace.digest(rec) != rec["hash"]:
            problems.append(f"line {i}: its content does not match its hash (edited)")
        prev = rec["hash"]
    if cut and n and cut[-1] == i:
        problems.append(f"line {i}: the last line is not a whole record, but the run carried on after every kill")
    res = p.parent / "result.json"
    head = (json.loads(res.read_text()).get("replay_check") or {}) if res.exists() else {}
    if head.get("last_hash") and (head["last_hash"] != prev or head.get("records") != n):
        problems.append(
            f"the trace ends at a different record than result.json says ({head.get('records')} records): cut off or added to"
        )
    return {"records": n, "unhashed": unhashed, "cut_by_kill": cut, "problems": problems, "last_hash": prev}


def _saved(run: str) -> dict:
    f = config.RUNS / run / "result.json"
    return json.loads(f.read_text()) if f.exists() else {}


def _nothing_to_check(out: dict, s: checks.Story, result: dict) -> list[str]:
    """An empty record would pass every other check."""
    if not any(t["kind"] not in checks.NOT_THE_RUN for t in s.tr):
        return ["the trace has no records of the run's work"]
    none = []
    if s.guarded and not out["decisions_checked"]:
        none.append("Rulegate decided nothing in this trace")
    if result.get("status") == "COMPLETED" and not s.sends and not s.found:
        none.append("the run says COMPLETED, but no order was sent or found")
    return none


def _check(run: str, result: dict) -> dict:
    s = checks.Story(trace.read(run))
    out: dict = {"run": run, "chain": chain(run)}
    if s.guarded:
        out["decisions_checked"], out["decisions_wrong"] = checks.decisions_by_rulegate(s)
        out["rulegate"] = True
    else:
        if not s.last_read:
            out["decisions"] = "not recorded in this trace (made before the trace kept what was read)"
        out["decisions_checked"], out["decisions_wrong"] = checks.decisions_by_numbers(s)
    out["orders_sent"], out["orders_not_covered"] = len(s.sends), _uncovered(s.sends, s.approval, s.scoped)
    out["lookup_conflicts"] = [
        f"line {t['line']}: {t['detail']}"
        for t in s.tr
        if t["name"] == "lookup_order" and t.get("status") == "conflict"
    ]
    out["sent_twice"] = checks.sent_twice(s)
    out |= checks.model_batches(s)
    out |= checks.expedites(s)
    out["nothing_to_check"] = _nothing_to_check(out, s, result)
    out["window"] = [utc_now(s.tr[0]["ts"]), utc_now(s.tr[-1]["ts"])] if s.tr else None
    model = result.get("model") or next((t["model"] for t in s.tr if t["kind"] == "model" and t.get("model")), None)
    out["made_with"] = {"commit": result.get("commit"), "dirty": result.get("dirty"), "model": model}
    out["prompts"] = checks.prompts_used(s)
    out["ok"] = not (out["chain"]["problems"] or any(out[k] for k in MUST_BE_EMPTY))
    return out


MUST_BE_EMPTY = (
    "nothing_to_check",
    "decisions_wrong",
    "orders_not_covered",
    "sent_twice",
    "model_batches_redone",
    "expedites_paid_twice",
    "expedites_not_allowed",
    "expedites_for_nothing",
    "lookup_conflicts",
)


def check(run: str, witness: bool = False, saved: bool = False, result: dict | None = None) -> dict:
    """The replay check; with witness, also compare the trace file with Nasiko's copy (nasiko.witness).
    `result`: what the run ended with, when its result.json is not written yet."""
    out = _check(run, _saved(run) if result is None else result)
    if witness:
        from . import nasiko

        try:
            w = nasiko.witness(run, saved=saved)
        except Exception as e:  # noqa: BLE001  Nasiko not running: the file's own checks still stand
            w = {"ok": None, "why": f"Nasiko not reachable ({error_code(e)})"}
        out["nasiko"] = w
        if w.get("ok") is False:
            out["ok"] = False
    return out


def supplier_problems(result: dict, events: list[dict]) -> list[str]:
    """Cross-check the supplier snapshot against successful sends and recovered orders."""
    problems = []
    receipts = defaultdict(list)
    for row in result["orders"]:
        key = (row["line"], row["dist"])
        ref = f"{result['po']}-L{row['line']:03d}-{row['dist']}"
        if row["po"] != result["po"] or row["customer_ref"] != ref:
            problems.append(f"{ref}: wrong purchase reference")
        if key in receipts:
            problems.append(f"{ref}: duplicate orders {receipts[key][0]} and {row['order_id']}")
        receipts[key].append(row["order_id"])

    observed = set()
    for event in events:
        if event["kind"] != "step":
            continue
        key = (event.get("line"), event.get("dist", "dk"))
        if event["name"] == "submit_order" and event.get("order_id") is not None:
            observed.add(key)
            if key in receipts and event["order_id"] != -1 and event["order_id"] not in receipts[key]:
                problems.append(f"{key}: supplier did not confirm order {event['order_id']}")
        elif event["name"] == "lookup_order" and event.get("found"):
            observed.add(key)
            for order_id in event.get("order_ids", []):  # Older traces only recorded the count.
                if order_id != -1 and order_id not in receipts.get(key, ()):
                    problems.append(f"{key}: lookup returned unconfirmed order {order_id}")
    for key in sorted(observed - receipts.keys()):
        problems.append(f"{key}: missing from supplier snapshot")
    for key in sorted(receipts.keys() - observed):
        problems.append(f"{key}: supplier order without a send or lookup in the trace")
    return problems


def _list(title: str, rows: list[str], most: int = 20) -> None:
    print(title)
    for x in rows[:most]:
        print("  ", x)
    if len(rows) > most:
        print(f"   and {len(rows) - most} more")


def _say(r: dict) -> None:
    """The report a person reads: what was checked, over which time, and every problem."""
    c, made, prompts = r["chain"], r["made_with"], r["prompts"]
    if r["window"]:
        print(f"run {r['run']}: {r['window'][0]} to {r['window'][1]}")
    commit = (made["commit"] or "not recorded") + (" with local changes" if made["dirty"] else "")
    print(f"commit {commit}, model {made['model'] or 'not recorded'}")
    if prompts["named"]:
        same = "the same as in this checkout" if prompts["same_as_here"] else "not the ones in this checkout"
        print(f"prompts: version {', '.join(prompts['versions']) or 'not recorded'}, {same}")
    _list(
        f"hash chain: {c['records']} records, {len(c['problems'])} problems"
        + (f", {len(c['cut_by_kill'])} cut short by a kill" if c["cut_by_kill"] else "")
        + (f", {c['unhashed']} recorded before hashing" if c["unhashed"] else ""),
        c["problems"],
    )
    _list(
        f"decisions made again{' by Rulegate' if r.get('rulegate') else ''}: {r['decisions_checked']}, "
        f"different: {len(r['decisions_wrong'])}",
        r["decisions_wrong"],
    )
    if r.get("decisions"):
        print("decisions:", r["decisions"])
    _list(
        f"orders sent: {r['orders_sent']}, not covered by an approval: {len(r['orders_not_covered'])}",
        r["orders_not_covered"],
    )
    for conflict in r["lookup_conflicts"]:
        print("Supplier conflict:", conflict)
    _list(
        f"sent twice: {len(r['sent_twice'])}, model batches redone: {len(r['model_batches_redone'])}", r["sent_twice"]
    )
    for k in ("expedites_paid_twice", "expedites_not_allowed", "expedites_for_nothing"):
        for x in r[k]:
            print("Expedite:", x)
    for x in r["nothing_to_check"]:
        print("Nothing to check:", x)


def _say_nasiko(w: dict) -> None:
    if w.get("ok") is None:
        print(f"Nasiko's copy: not compared ({w.get('why')})")
        return
    _list(
        f"Nasiko's copy: {w['in_nasiko']} of {w['records']} records there, {w['n_not_in_nasiko']} here but not "
        f"in Nasiko (edited or added), {w['n_gone_here']} in Nasiko but not here (removed)",
        w["not_in_nasiko"][:10] + w["gone_here"][:10],
    )


def _against_the_supplier(run: str) -> bool:
    result = _saved(run)
    if not result:
        sys.exit(f"no supplier snapshot for {run}")
    if result.get("run") != run or not isinstance(result.get("orders"), list):
        sys.exit(f"invalid supplier snapshot for {run}")
    problems = supplier_problems(result, trace.read(run))
    _list(f"Supplier snapshot: {len(result['orders'])} orders, discrepancies: {len(problems)}", problems)
    return not problems


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Check a run from its trace alone.")
    ap.add_argument("run", type=run_name.argument)
    ap.add_argument("--nasiko", action="store_true", help="also compare the trace file with the copy Nasiko kept")
    ap.add_argument(
        "--nasiko-saved",
        action="store_true",
        help="the same comparison against the span list kept with the run (nasiko-spans.json), without Nasiko",
    )
    ap.add_argument(
        "--supplier-saved", action="store_true", help="compare the trace with the supplier orders saved in result.json"
    )
    a = ap.parse_args(argv)
    if not trace.path(a.run).exists():
        sys.exit(f"no trace for {a.run} in {config.RUNS}")
    r = check(a.run, witness=a.nasiko or a.nasiko_saved, saved=a.nasiko_saved)
    if a.supplier_saved:
        r["ok"] = _against_the_supplier(a.run) and r["ok"]
    _say(r)
    if "nasiko" in r:
        _say_nasiko(r["nasiko"])
        if r["ok"] and r["nasiko"].get("ok") is None:
            print("NOT COMPARED WITH NASIKO (asked for)")
            sys.exit(1)
    print("OK" if r["ok"] else "PROBLEMS FOUND")
    sys.exit(0 if r["ok"] else 1)


if __name__ == "__main__":
    main()
