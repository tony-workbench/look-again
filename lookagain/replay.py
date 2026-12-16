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
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict

from . import config, rules, trace
from .decide import classify


def chain(run: str) -> dict:
    p = trace.path(run)
    prev, n, cut, unhashed, problems = trace.GENESIS, 0, [], 0, []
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
        problems.append(f"the trace ends at a different record than result.json says ({head.get('records')} records): cut off or added to")
    return {"records": n, "unhashed": unhashed, "cut_by_kill": cut, "problems": problems, "last_hash": prev}


def _check(run: str) -> dict:
    out = {"run": run, "chain": chain(run)}
    tr = trace.read(run)
    receipts = defaultdict(list)   # line -> [(ts, version, receipt)]
    for t in tr:
        if t["kind"] == "relate" and t["name"] == "save_receipts" and str(t.get("status")).startswith("ok"):
            for r in t.get("receipts") or []:
                receipts[r["line"]].append((t["ts"], t.get("version", 1), r))

    def approval(line: int, ts: float) -> dict | None:
        xs = [(v, when, r) for (when, v, r) in receipts[line] if when <= ts]
        return max(xs, key=lambda x: (x[0], x[1]))[2] if xs else None   # newest version; on a tie, the later

    sends = [t for t in tr if t["kind"] == "step" and t["name"] == "submit_order"]
    if any(t["kind"] == "rules" for t in tr):
        return _with_rulegate(out, tr, receipts, approval, sends)
    reads = {}
    for t in tr:
        if t["kind"] == "step" and t["name"] == "read_offer:pre_order" and t.get("offer"):
            reads[t["line"]] = t   # the last read before ordering
    asked = {t["line"] for t in tr if t.get("line") and (t["name"] == "ask_card" or (t["name"] == "ask_create" and t.get("reason") == "CHANGED_LINE"))}
    # way 3 asks the manager to approve the whole PO again after the crash: every line read after that is asked
    again = [t["ts"] for t in tr if t["name"] == "ask_create" and t.get("ask") == "po_reapproval"]
    if again:
        asked |= {ln for ln, rd in reads.items() if rd["ts"] >= min(again)}
    found = {t["line"] for t in tr if t["kind"] == "repair" and t["name"] == "merge_half_record"
             or t["kind"] == "step" and t["name"] == "lookup_order" and t.get("found")}   # found, or still processing
    sent_lines = {t["line"] for t in sends}
    decisions, wrong = 0, []
    if not reads:
        out["decisions"] = "not recorded in this trace (made before the trace kept what was read)"
    for line, rd in sorted(reads.items()):
        rc = approval(line, rd["ts"])
        if not rc:
            continue
        decisions += 1
        cls = classify(rc, rd["offer"], rc["qty"])
        if cls == "changed" and line not in asked:
            wrong.append(f"line {line}: changed ({cls}) but the manager was not asked")
        if cls != "changed" and line not in sent_lines | found and line not in asked:
            wrong.append(f"line {line}: {cls} but never ordered")
        if cls != "changed":
            for s in (x for x in sends if x["line"] == line and x.get("dist") == rd["offer"].get("dist")):
                if s.get("unit_price") is not None and abs(s["unit_price"] - rd["offer"]["unit_price"]) > 1e-9 and line not in asked:
                    wrong.append(f"line {line}: ordered at USD {s['unit_price']}, read USD {rd['offer']['unit_price']}")
    out["decisions_checked"], out["decisions_wrong"] = decisions, wrong

    out["orders_sent"], out["orders_not_covered"] = len(sends), _uncovered(sends, approval, any(r.get("limits") is not None for rs in receipts.values() for (_, _, r) in rs))
    return _finish(out, tr)


def _uncovered(sends: list[dict], approval, scoped: bool = True) -> list[str]:
    """Orders no approval covers. `scoped`: the run records an approval per line (every run since
    approvals were scoped); then an order for a line with no approval at all is not covered."""
    bad = []
    for s in sends:
        rc = approval(s["line"], s["ts"])
        if rc is None:
            if scoped:
                bad.append(f"line {s['line']}: no approval recorded for this line")
            continue
        if rc.get("limits") is None:
            continue   # recorded before approvals were scoped
        if rc.get("approvers") is not None:   # rule 8, worked out again from who signed, not taken from the record
            rc = {**rc, "authority": rules.authority(rc["approvers"], rc.get("extra_usd") or 0.0, rc.get("po_total"))}
        kind, why = rules.order_kind(rc, s.get("dist") or "dk", s.get("qty") or 0, s.get("unit_price") or 0, None)
        if kind in ("order.outside", "order.unauthorized") or rules.expired(rc, s["ts"]):
            bad.append(f"line {s['line']}: {why or 'the approval had run out'}")
    return bad


def _with_rulegate(out: dict, tr: list[dict], receipts, approval, sends) -> dict:
    """Every Rulegate decision of the run, made again by a fresh Rulegate from the recorded events."""
    db = rules.connect(":memory:")
    wrong, checks, last_read = [], 0, {}
    asked = {t["line"] for t in tr if t.get("line") and t["name"] in ("ask_card", "ask_create")}
    found = {t["line"] for t in tr if t["kind"] == "repair" and t["name"] == "merge_half_record"
             or t["kind"] == "step" and t["name"] == "lookup_order" and t.get("found")}   # found, or still processing

    def found_after(k: int, target: str) -> bool:
        """A lookup after decision k found the order at that line and supplier, and nothing was sent there after it."""
        line, _, dist = target.partition("/")
        at = lambda x: str(x.get("line")) == line and (x.get("dist") or "dk") == (dist or "dk")
        hit = any(x["kind"] == "step" and x["name"] == "lookup_order" and x.get("found") and at(x) for x in tr[k + 1:])
        return hit and not any(x["kind"] == "step" and x["name"] == "submit_order" and at(x) for x in tr[k + 1:])

    for k, t in enumerate(tr):
        if t["kind"] == "step" and t["name"] == "read_offer:pre_order" and t.get("offer"):
            last_read[t["line"]] = t
        if t["kind"] != "rules":
            continue
        if t["name"] == "note":
            if t["act_kind"].startswith("offer.") and t.get("line") in last_read:   # the change, from the numbers read
                rd = last_read[t["line"]]
                rc = approval(t["line"], rd["ts"])
                if rc and t["act_kind"] not in [k for k, _ in rules.facts(rc, rd["offer"], rc["qty"])]:
                    wrong.append(f"line {t['line']}: {t['act_kind']} recorded, but the numbers read do not show it")
            rules.note(db, t["act_kind"], t["target"], t.get("text") or "")
            continue
        checks += 1
        again = rules.check(db, t["act_kind"], t["target"], t.get("text") or "")
        if (again["decision"], again["rules"]) != (t.get("decision"), t.get("rules")):
            wrong.append(f"line {t.get('line')}: Rulegate said {t.get('decision')} {t.get('rules')} in the run, "
                         f"{again['decision']} {again['rules']} again")
        looked_up = "order.lookup" in (t.get("first") or []) and found_after(k, t["target"])   # already ordered: nothing to ask
        if t.get("decision") == "do_first" and "approve" in (t.get("first") or []) and t.get("line") not in asked \
                and not looked_up:
            wrong.append(f"line {t.get('line')}: sent back to the manager, but the manager was not asked")
    for rd in last_read.values():   # every change the numbers show was recorded before the line's check
        rc = approval(rd["line"], rd["ts"])
        want = {k for k, _ in rules.facts(rc, rd["offer"], rc["qty"])} if rc else set()
        got = {t["act_kind"] for t in tr if t["kind"] == "rules" and t["name"] == "note" and t.get("line") == rd["line"]
               and t["act_kind"].startswith("offer.") and t["ts"] >= rd["ts"]}
        if want - got:
            wrong.append(f"line {rd['line']}: read {sorted(want - got)} but it is not in Rulegate's history")
    sent_lines = {t["line"] for t in sends}
    for t in tr:   # a line Rulegate allowed before ordering was ordered (or found already ordered), or asked
        if t["kind"] == "rules" and t["name"] == "check" and t.get("decision") == "allow" and t.get("line") is not None \
                and t["line"] not in sent_lines | found | asked and t["act_kind"] not in ("order.again",):
            wrong.append(f"line {t['line']}: Rulegate allowed it, but it was never ordered")
    allowed = {}
    for t in tr:
        if t["kind"] == "rules" and t["name"] == "check":
            allowed[(t.get("line"), t["target"])] = t.get("decision") == "allow"
        if t["kind"] == "step" and t["name"] == "submit_order":
            k = (t["line"], rules.target(t["line"], t.get("dist") or "dk"))
            if not allowed.get(k):
                wrong.append(f"line {t['line']}: sent without Rulegate allowing it")
            allowed[k] = False   # one allow covers one send
    out["decisions_checked"], out["decisions_wrong"], out["rulegate"] = checks, wrong, True
    out["orders_sent"], out["orders_not_covered"] = len(sends), _uncovered(sends, approval, any(r.get("limits") is not None for rs in receipts.values() for (_, _, r) in rs))
    return _finish(out, tr)


def _finish(out: dict, tr: list[dict]) -> dict:

    out["lookup_conflicts"] = [f"line {t['line']}: {t['detail']}" for t in tr
                               if t["name"] == "lookup_order" and t.get("status") == "conflict"]
    twice, last_lookup = [], {}
    seen = defaultdict(int)
    for t in tr:
        if t["kind"] == "step" and t["name"] == "lookup_order":
            last_lookup[(t["line"], t.get("dist") or "dk")] = t.get("found")
        if t["kind"] == "step" and t["name"] == "submit_order":
            key = (t["line"], t.get("dist") or "dk")
            if seen[key] and last_lookup.get(key) != 0:
                twice.append(f"line {key[0]} at {key[1]}: sent again without a lookup that found nothing")
            seen[key] += 1
            last_lookup.pop(key, None)   # one lookup that found nothing covers one send
    out["sent_twice"] = twice
    # A match batch asked twice: by the same worker is a real repeat; asked again by a later worker
    # after the earlier one was killed is the task the kill cut off (its answer came back, but the
    # worker died before Dapr recorded the activity as done), which is redone as a whole by design.
    calls = defaultdict(list)
    for t in tr:
        if t["kind"] == "model" and t["name"] == "match_lines":
            calls[tuple(t.get("lines") or [])].append(t.get("boot"))
    boots = [t.get("boot") for t in tr]
    last_boot = boots[-1] if boots else None
    out["model_batches_redone"] = sorted(str(k) for k, bs in calls.items()
                                         if len(bs) > 1 and (len(set(bs)) < len(bs) or last_boot in bs[:-1]))
    out["model_batches_cut_by_kill"] = sorted(str(k) for k, bs in calls.items()
                                              if len(bs) > 1 and str(k) not in out["model_batches_redone"])

    # Rule 9: each expedite paid once, and only after an answer that allowed it (Rulegate's note).
    paid = defaultdict(int)
    allowed = defaultdict(list)
    for t in tr:
        if t["kind"] == "rules" and t["name"] == "note" and t.get("act_kind") == "approve.expedite":
            allowed[str(t.get("target"))].append(t["ts"])
    guarded = any(t["kind"] == "rules" for t in tr)
    out["expedites_paid"], out["expedites_paid_twice"], out["expedites_not_allowed"] = 0, [], []
    out["expedites_for_nothing"] = []   # approved and sent, but nothing was left to bring forward
    for t in tr:
        if t["kind"] == "step" and t["name"] == "expedite" and t.get("how") == "sent":
            out["expedites_paid"] += 1
            paid[t.get("order_id")] += 1
            if t.get("charged_usd") == 0:
                out["expedites_for_nothing"].append(f"line {t.get('line')}: order {t.get('order_id')} expedited with nothing left to come")
            if paid[t.get("order_id")] == 2:
                out["expedites_paid_twice"].append(f"line {t.get('line')}: order {t.get('order_id')} expedited twice")
            if guarded and not any(ts <= t["ts"] for ts in allowed[str(t.get("line"))]):
                out["expedites_not_allowed"].append(f"line {t.get('line')}: expedited without the manager's answer")

    c = out["chain"]
    out["ok"] = not (c["problems"] or out["decisions_wrong"] or out["orders_not_covered"] or twice
                     or out["model_batches_redone"] or out["expedites_paid_twice"] or out["expedites_not_allowed"]
                     or out["expedites_for_nothing"] or out["lookup_conflicts"])
    return out


def check(run: str, witness: bool = False, saved: bool = False) -> dict:
    """The replay check; with witness, also compare the trace file with Nasiko's copy (nasiko.witness)."""
    out = _check(run)
    if witness:
        from . import nasiko
        try:
            w = nasiko.witness(run, saved=saved)
        except Exception as e:   # noqa: BLE001  Nasiko not running: the file's own checks still stand
            w = {"ok": None, "why": f"Nasiko not reachable ({type(e).__name__})"}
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


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("run")
    ap.add_argument("--nasiko", action="store_true", help="also compare the trace file with the copy Nasiko kept")
    ap.add_argument("--nasiko-saved", action="store_true",
                    help="the same comparison against the span list kept with the run (nasiko-spans.json), without Nasiko")
    ap.add_argument("--supplier-saved", action="store_true",
                    help="compare the trace with the supplier orders saved in result.json")
    a = ap.parse_args()
    if not trace.path(a.run).exists():
        sys.exit(f"no trace for {a.run} in {config.RUNS}")
    r = check(a.run, witness=a.nasiko or a.nasiko_saved, saved=a.nasiko_saved)
    if a.supplier_saved:
        snapshot = config.RUNS / a.run / "result.json"
        if not snapshot.exists():
            sys.exit(f"no supplier snapshot for {a.run}")
        result = json.loads(snapshot.read_text())
        if result.get("run") != a.run or not isinstance(result.get("orders"), list):
            sys.exit(f"invalid supplier snapshot for {a.run}")
        problems = supplier_problems(result, trace.read(a.run))
        print(f"Supplier snapshot: {len(result['orders'])} orders, discrepancies: {len(problems)}")
        for problem in problems[:20]:
            print("  ", problem)
        if problems:
            r["ok"] = False
    c = r["chain"]
    print(f"hash chain: {c['records']} records, {len(c['problems'])} problems"
          + (f", {len(c['cut_by_kill'])} cut short by a kill" if c["cut_by_kill"] else "")
          + (f", {c['unhashed']} recorded before hashing" if c["unhashed"] else ""))
    for p in c["problems"][:20]:
        print("  ", p)
    print(f"decisions made again{' by Rulegate' if r.get('rulegate') else ''}: {r['decisions_checked']}, "
          f"different: {len(r['decisions_wrong'])}")
    for w in r["decisions_wrong"][:20]:
        print("  ", w)
    print(f"orders sent: {r['orders_sent']}, not covered by an approval: {len(r['orders_not_covered'])}")
    for w in r["orders_not_covered"][:20]:
        print("  ", w)
    for conflict in r["lookup_conflicts"]:
        print("Supplier conflict:", conflict)
    print(f"sent twice: {len(r['sent_twice'])}, model batches redone: {len(r['model_batches_redone'])}")
    if "nasiko" in r:
        w = r["nasiko"]
        if w.get("ok") is None:
            print(f"Nasiko's copy: not compared ({w.get('why')})")
        else:
            print(f"Nasiko's copy: {w['in_nasiko']} of {w['records']} records there, {w['n_not_in_nasiko']} here but not "
                  f"in Nasiko (edited or added), {w['n_gone_here']} in Nasiko but not here (removed)")
            for x in w["not_in_nasiko"][:10] + w["gone_here"][:10]:
                print("  ", x)
    ok = r["ok"] and (r.get("nasiko") or {}).get("ok") is not None if "nasiko" in r else r["ok"]
    print("OK" if ok else "PROBLEMS FOUND" if not r["ok"] else "NOT COMPARED WITH NASIKO (asked for)")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
