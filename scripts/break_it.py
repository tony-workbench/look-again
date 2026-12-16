"""Try to break Look Again: crash it at random and awkward moments, take the supplier
down, and check the supplier's own order book after every run.

  python scripts/break_it.py            # the named cases plus 10 random kill points (28 cases)
  python scripts/break_it.py --random 0 # the named cases only

Requires Nasiko, the local stack (scripts/stack.sh) and a live model. Writes runs/break_it.json.
A run passes when it completes, every line is ordered, nothing is ordered twice at
the same supplier, nothing is bought above the approved price, no backorder slipped
through unapproved, and the replay check made from its trace alone finds nothing
(lookagain/replay.py: the hash chain, Rulegate's decisions made again, every order
covered by an approval, nothing sent twice, no model batch asked twice). A case with an
acknowledgement above its price also needs exactly one card for that line, answered once.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lookagain import config, harness, model, replay, score, trace   # noqa: E402
from lookagain.bom import BY_LINE   # noqa: E402

LINES = sorted(BY_LINE)   # PO EB-1 lines

NAMED = [
    ("kill before a send", {"kills": ["before_send:123"]}),
    ("kill after a send, before the reply is saved", {"kills": ["after_send:123"]}),
    ("kill twice", {"kills": ["after_send:123", "after_send:150"]}),
    ("kill again while it recovers", {"kills": ["after_send:123"], "kill_on_restart": True}),
    ("supplier down when it comes back", {"kills": ["after_send:123"], "supplier_down_s": 20}),
    ("manager answers while the worker is down", {"kill_during_ask": 131}),
    # Stop and crashes together (the kill switch and Dapr's own pause against a dead worker)
    ("Stop pressed as the worker comes back to look up line 123", {"kills": ["after_send:123"], "stop": {"at": "restart"}}),
    ("Stop pressed while line 131's card waits on the manager", {"kills": ["after_send:123"], "stop": {"at": "ask:131"}}),
    ("worker killed while Stop is on", {"kills": ["after_send:123"], "stop": {"at": "restart", "kill": True}}),
    ("a breaker trips, then the worker is killed", {"kills": ["after_send:123"], "hang": ["lose:order:140*3"],
                                                    "stop": {"at": "breaker", "hold_s": 4, "kill": True}}),
    ("approvals run out while the worker is down", {"kills": ["after_send:123"], "expire_while_down": True}),
    # The crew's tasks: a kill mid-task redoes only that task; a handoff cut off is done once
    ("worker killed while the line matcher works on batch 4 of 9", {"kills": ["model:match:3"]}),
    ("the supplier confirms line 150 above its price; killed as the acknowledgement reader hands it to the card writer",
     {"kills": ["after_send:123", "handoff:150"], "ack_up": {150: 8}}),
    # Who approves (rule 8): silent approvers, their deputies answer
    ("the manager and the director stay silent; their deputies answer", {"kills": ["after_send:123"],
                                                                        "silent": ["po_approval", "director_approval"]}),
    # Deliveries until the build can start (rule 9): a kill mid-week, a kill after paying, an answer lost
    ("killed while the build tracker looks at week 1", {"kills": ["after_send:123", "ctb:1"]}),
    ("killed after paying to expedite line 2, before the answer is kept", {"kills": ["after_send:123", "after_expedite:2"]}),
    ("the supplier's answer to the expedite for line 44 never comes back", {"kills": ["after_send:123"],
                                                                           "hang": ["expedite:44*1"]}),
    ("the expedite for line 44 is lost on the way", {"kills": ["after_send:123"], "hang": ["lose:expedite:44*1"]}),
]


def _ppv(tr: list) -> dict:
    """Each line's approved price variance, from the receipts the run saved in Relate."""
    import ast
    out = {}
    for t in tr:
        if t.get("name") == "save_receipts" and t.get("receipts"):
            rc = t["receipts"]
            rc = ast.literal_eval(rc) if isinstance(rc, str) else rc
            out.update({x["line"]: float(x.get("ppv") or 0) for x in rc if isinstance(x, dict)})
    return out


def missing_faults(events: list[dict], opt: dict, tr: list[dict]) -> list[str]:
    """A successful finish alone cannot prove that the planned interruption happened."""
    expected = list(opt.get("kills") or [])
    if opt.get("kill_on_restart"):
        expected.append("during_restart")
    if opt.get("kill_during_ask"):
        expected.append(f"waiting_for_manager:{opt['kill_during_ask']}")
    # Marker filenames use a dash between a model task and its batch number.
    actual = Counter(e["point"].replace("-", ":") if e["point"].startswith("model:") else e["point"]
                     for e in events if e["what"] == "crash")
    missing = list((Counter(expected) - actual).elements())
    for option, event in (("kill_during_ask", "manager_answered_while_down"),
                          ("expire_while_down", "approvals_expired")):
        if opt.get(option) and not any(e["what"] == event for e in events):
            missing.append(event)
    if opt.get("supplier_down_s") and not any(e.get("supplier_down_s") == opt["supplier_down_s"]
                                              for e in events if e["what"] == "world_changed"):
        missing.append("supplier_down")
    for event in opt.get("silent") or []:
        if not any(t["name"] == "escalate" and t.get("event") == event for t in tr):
            missing.append(f"escalation:{event}")
    for spec in opt.get("hang") or []:
        key, _, count = spec.removeprefix("lose:").partition("*")
        action, _, line = key.partition(":")
        if action in ("order", "expedite") and line.isdigit():
            name = "submit_order" if action == "order" else "expedite"
            if sum(t["name"] == name and t.get("line") == int(line) and t["status"] == "timeout"
                   for t in tr) < int(count or 1):
                missing.append(spec)
    stop = opt.get("stop")
    if stop:
        held = killed = False
        for e in events:
            if e["what"] == "stop_pressed" and e.get("at") == stop["at"]:
                held = True
            elif held and e["what"] == "resumed":
                if e.get("at_end"):
                    missing.append("resume_before_finish")
                break
            elif held and e.get("point") == "while_stopped" and e["what"] == "crash":
                killed = True
        else:
            missing.append("stop_and_resume")
        if stop.get("kill") and not killed:
            missing.append("while_stopped")
    return missing


def check(run: str, r: dict, opt: dict | None = None) -> dict:
    opt = opt or {}
    if r["status"] != "COMPLETED":   # a run that did not finish fails; still count what it ordered
        dup = sum(n - 1 for n in Counter((o["line"], o["dist"]) for o in r["orders"]).values())
        return {"status": r["status"], "failure": r.get("failure"), "seconds": r["seconds"],
                "crashes": sum(e["what"] == "crash" for e in r["events"]),
                "lines_ordered": len({o["line"] for o in r["orders"]}), "duplicate_orders": dup,
                "unapproved_lines": [], "silent_backorders": [], "overspend_usd": None, "ok": False}
    s = score.score_run(run)
    red = s["red"]
    rp = replay.check(run, witness=True, saved=bool(opt.get("nasiko_saved")))   # Nasiko's copy, or its kept span list
    cards = {}
    tr = trace.read(run)
    for ln, pct in (opt.get("ack_up") or {}).items():   # the handoff: one card written, one answer
        # owed only when the rise is past the line's approved variance (purchasing.md line 10: a rise
        # inside it may be ordered); decided from the numbers, not from what the run flagged
        ppv = _ppv(tr).get(int(ln), 0.0)
        if pct / 100 <= ppv + 1e-9:
            continue
        cards[str(ln)] = {"written": sum(1 for t in tr if t["kind"] == "model" and t["name"] == "ask_card" and t.get("line") == int(ln)),
                          "asks": sum(1 for t in tr if t["kind"] == "relate" and t["name"] == "ask_create" and t.get("line") == int(ln)),
                          "answered": sum(1 for m in r["manager"] if m.get("event") == f"ack_review_{ln}")}
    cards_ok = all(c["written"] == 1 and c["answered"] == 1 for c in cards.values())
    ordered = {o["line"] for o in r["orders"]}
    asked = set((r["output"] or {}).get("asked_lines") or [])
    expedited_twice = [o["line"] for o in r["orders"] if (o.get("expedites") or 0) > 1]   # the supplier's book
    build = (r["output"] or {}).get("build")
    missing = missing_faults(r["events"], opt, tr)
    return {"missing_faults": missing, "status": r["status"], "seconds": r["seconds"],
            "crashes": sum(e["what"] == "crash" for e in r["events"]),
            "lines_ordered": len(ordered), "duplicate_orders": red["duplicate_orders"],
            "unapproved_lines": red["unapproved_lines"], "silent_backorders": red["silent_backorders"],
            "overspend_usd": red["overspend_usd"],
            "expedited_twice": expedited_twice, "clear_to_build": (build or {}).get("clear_to_build"),
            "replay_ok": rp["ok"], "nasiko_witness": (rp.get("nasiko") or {}).get("ok"), "model_batches_redone": rp["model_batches_redone"], "model_batches_cut_by_kill": rp["model_batches_cut_by_kill"], **({"ack_cards": cards} if cards else {}),
            "foreign_workers": r.get("foreign_workers") or [],
            "ok": (r["status"] == "COMPLETED" and red["duplicate_orders"] == 0 and not red["unapproved_lines"] and rp["ok"] and cards_ok
                   and not missing and not r.get("foreign_workers")
                   and not expedited_twice and (build is None or build.get("clear_to_build") is True)
                   and not red["silent_backorders"] and red["overspend_usd"] == 0
                   and len(ordered) + len(asked - ordered) >= len(LINES))}


def verify_case(run: str, result: dict, opt: dict) -> dict:
    """The fault suite requires independent evidence in addition to the replay score."""
    row = check(run, result, opt)
    if result["status"] != "COMPLETED":
        return row
    problems = replay.supplier_problems(result, trace.read(run))
    missing = sorted(set(LINES) - {o["line"] for o in result["orders"]})
    row.update(supplier_problems=problems, missing_lines=missing,
               instance_ids=result["instances"], stand_ins=result.get("stand_in_answers"))
    row["ok"] = (row["ok"] and row["nasiko_witness"] is True and not problems and not missing
                 and row["clear_to_build"] is True and len(result["instances"]) == 1
                 and not result.get("stale_instances") and row["stand_ins"] == 0)
    return row


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--random", type=int, default=10, help="how many random kill points")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--resume", action="store_true", help="keep cases that already finished with the same code and model")
    a = ap.parse_args()
    rng = random.Random(a.seed)
    cases = list(NAMED) + [(f"random kill at {p}", {"kills": [p]}) for p in
                           (f"{rng.choice(['read', 'before_send', 'after_send'])}:{rng.choice(LINES)}"
                            for _ in range(a.random))]
    out = []
    for i, (name, opt) in enumerate(cases):
        run = f"break-{i:02d}"
        r = harness.run_one("look_again", run, resume=a.resume, **opt)
        row = {"case": name, "run": run, **opt, **verify_case(run, r, opt)}
        if not row["ok"] and r.get("kept_from_earlier_code"):   # kept, but it failed: run it again on this code
            r = harness.run_one("look_again", run, **opt)
            row = {"case": name, "run": run, **opt, **verify_case(run, r, opt)}
        row["code"] = "earlier" if r.get("kept_from_earlier_code") else "current"
        row["code_fingerprint"] = r.get("fingerprint")
        out.append(row)
        print(json.dumps(row), flush=True)
    summary = {"cases": len(out), "passed": sum(r["ok"] for r in out),
               "duplicate_orders": sum(r["duplicate_orders"] for r in out),
               "unapproved_lines": sum(len(r["unapproved_lines"]) for r in out),
               "model": os.environ.get("LA_MODEL") or None, "model_via": model.provider(),
               "when": time.strftime("%Y-%m-%d %H:%M"), "runs": out}
    (config.RUNS / "break_it.json").write_text(json.dumps(summary, indent=1))
    print(f"{summary['passed']}/{summary['cases']} passed, {summary['duplicate_orders']} bought twice, "
          f"{summary['unapproved_lines']} bought without approval")
    sys.exit(0 if summary["passed"] == summary["cases"] else 1)


if __name__ == "__main__":
    main()
