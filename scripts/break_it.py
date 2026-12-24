"""Try to break Look Again: crash it at random and awkward moments, take the supplier
down, and check the supplier's own order book after every run.

  python scripts/break_it.py              # the named cases, 10 random kill points, and the slow case
  python scripts/break_it.py --random 0   # without the random kill points
  python scripts/break_it.py --list       # the cases and their numbers
  python scripts/break_it.py --only 1 10  # two of them, no summary file

Requires Nasiko, the local stack (scripts/stack.sh) and a live model. Progress goes to stderr, one JSON
line per case; the summary to stdout and, with every case, to runs/break_it.json. Each case is PASS,
FAIL, BLOCKED (a service or the model did not answer) or NOT RUN (after a blocked one).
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
import random
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import exam_run  # noqa: E402

from lookagain import (  # noqa: E402
    budget,
    config,
    harness,
    harness_options,
    machine,
    model,
    replay,
    safety,
    score,
    settings,
    trace,
)
from lookagain.bom import BY_LINE  # noqa: E402
from lookagain.log import utc_now  # noqa: E402

LINES = sorted(BY_LINE)  # PO EB-1 lines

NAMED = [
    ("kill before a send", {"kills": ["before_send:123"]}),
    ("kill after a send, before the reply is saved", {"kills": ["after_send:123"]}),
    ("kill twice", {"kills": ["after_send:123", "after_send:150"]}),
    ("kill again while it recovers", {"kills": ["after_send:123"], "kill_on_restart": True}),
    ("supplier down when it comes back", {"kills": ["after_send:123"], "supplier_down_s": 20}),
    ("manager answers while the worker is down", {"kill_during_ask": 131}),
    # Stop and crashes together (the kill switch and Dapr's own pause against a dead worker)
    (
        "Stop pressed as the worker comes back to look up line 123",
        {"kills": ["after_send:123"], "stop": {"at": "restart"}},
    ),
    (
        "Stop pressed while line 131's card waits on the manager",
        {"kills": ["after_send:123"], "stop": {"at": "ask:131"}},
    ),
    ("worker killed while Stop is on", {"kills": ["after_send:123"], "stop": {"at": "restart", "kill": True}}),
    (
        "a breaker trips, then the worker is killed",
        {
            "kills": ["after_send:123"],
            "hang": ["lose:order:140*3"],
            "stop": {"at": "breaker", "hold_s": 4, "kill": True},
        },
    ),
    ("approvals run out while the worker is down", {"kills": ["after_send:123"], "expire_while_down": True}),
    # The crew's tasks: a kill mid-task redoes only that task; a handoff cut off is done once
    ("worker killed while the line matcher works on batch 4 of 9", {"kills": ["model:match:3"]}),
    (
        "the supplier confirms line 150 above its price; killed as the acknowledgement reader hands it to the card writer",
        {"kills": ["after_send:123", "handoff:150"], "ack_up": {150: 8}},
    ),
    # Who approves (rule 8): silent approvers, their deputies answer
    (
        "the manager and the director stay silent; their deputies answer",
        {"kills": ["after_send:123"], "silent": ["po_approval", "director_approval"]},
    ),
    # Deliveries until the build can start (rule 9): a kill mid-week, a kill after paying, an answer lost
    ("killed while the build tracker looks at week 1", {"kills": ["after_send:123", "ctb:1"]}),
    (
        "killed after paying to expedite line 2, before the answer is kept",
        {"kills": ["after_send:123", "after_expedite:2"]},
    ),
    (
        "the supplier's answer to the expedite for line 44 never comes back",
        {"kills": ["after_send:123"], "hang": ["expedite:44*1"]},
    ),
    ("the expedite for line 44 is lost on the way", {"kills": ["after_send:123"], "hang": ["lose:expedite:44*1"]}),
]

# An approval's life is on the managers' clock, which runs 360 times faster (LA_HUMAN_SCALE): ten hours are 100
# seconds here. Long enough for the first 123 lines, short enough to wait for.
APPROVAL_S = 10 * 3600
SLOW = [
    (
        "approvals run out by the clock while the worker is down",
        {
            "kills": ["after_send:123"],
            "expire_by_clock": True,
            "worker_env": {"LA_GRANT_TTL_S": str(APPROVAL_S)},
        },
    ),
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
    actual = Counter(
        e["point"].replace("-", ":") if e["point"].startswith("model:") else e["point"]
        for e in events
        if e["what"] == "crash"
    )
    missing = list((Counter(expected) - actual).elements())
    for option, event in (
        ("kill_during_ask", "manager_answered_while_down"),
        ("expire_while_down", "approvals_expired"),
        ("expire_by_clock", "approvals_expired"),
    ):
        if opt.get(option) and not any(e["what"] == event for e in events):
            missing.append(event)
    if opt.get("supplier_down_s") and not any(
        e.get("supplier_down_s") == opt["supplier_down_s"] for e in events if e["what"] == "world_changed"
    ):
        missing.append("supplier_down")
    for event in opt.get("silent") or []:
        if not any(t["name"] == "escalate" and t.get("event") == event for t in tr):
            missing.append(f"escalation:{event}")
    for spec in opt.get("hang") or []:
        key, _, count = spec.removeprefix("lose:").partition("*")
        action, _, line = key.partition(":")
        if action in ("order", "expedite") and line.isdigit():
            name = "submit_order" if action == "order" else "expedite"
            if sum(t["name"] == name and t.get("line") == int(line) and t["status"] == "timeout" for t in tr) < int(
                count or 1
            ):
                missing.append(spec)
    return missing + (_missing_stop(events, opt["stop"]) if opt.get("stop") else [])


def _missing_stop(events: list[dict], stop: dict) -> list[str]:
    """Stop was pressed where planned, the worker was killed while it was on if asked, and Resume came
    before the end."""
    missing, held, killed = [], False, False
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


def _cards(r: dict, opt: dict, tr: list[dict]) -> dict:
    """The handoff on an acknowledgement above its price: one card written, one answer. Owed only when the
    rise is past the line's approved variance (purchasing.md line 10: a rise inside it may be ordered);
    decided from the numbers, not from what the run flagged."""
    cards = {}
    for ln, pct in (opt.get("ack_up") or {}).items():
        line = int(ln)
        if pct / 100 <= _ppv(tr).get(line, 0.0) + 1e-9:
            continue
        mine = [t for t in tr if t.get("line") == line]
        cards[str(ln)] = {
            "written": sum(1 for t in mine if t["kind"] == "model" and t["name"] == "ask_card"),
            "asks": sum(1 for t in mine if t["kind"] == "relate" and t["name"] == "ask_create"),
            "answered": sum(1 for m in r["manager"] if m.get("event") == f"ack_review_{ln}"),
        }
    return cards


def _not_finished(r: dict) -> dict:
    """A run that did not finish fails; still count what it ordered."""
    dup = sum(n - 1 for n in Counter((o["line"], o["dist"]) for o in r["orders"]).values())
    return {
        "status": r["status"],
        "failure": r.get("failure"),
        "seconds": r["seconds"],
        "crashes": sum(e["what"] == "crash" for e in r["events"]),
        "lines_ordered": len({o["line"] for o in r["orders"]}),
        "duplicate_orders": dup,
        "unapproved_lines": [],
        "silent_backorders": [],
        "overspend_usd": None,
        "ok": False,
    }


def _passed(row: dict, every_line: bool) -> bool:
    """Everything a finished run must show."""
    must_be_empty = ("unapproved_lines", "silent_backorders", "missing_faults", "foreign_workers", "expedited_twice")
    return bool(
        every_line
        and row["duplicate_orders"] == 0
        and row["overspend_usd"] == 0
        and row["replay_ok"]
        and not any(row[k] for k in must_be_empty)
        and all(c["written"] == 1 and c["answered"] == 1 for c in (row.get("ack_cards") or {}).values())
        and row["clear_to_build"] in (None, True)
    )


def check(run: str, r: dict, opt: dict | None = None) -> dict:
    opt = opt or {}
    if r["status"] != "COMPLETED":
        return _not_finished(r)
    red = score.score_run(run)["red"]
    rp = replay.check(run, witness=True, saved=bool(opt.get("nasiko_saved")))  # Nasiko's copy, or its kept span list
    tr = trace.read(run)
    cards = _cards(r, opt, tr)
    out = r["output"] or {}
    build = out.get("build")
    ordered, asked = {o["line"] for o in r["orders"]}, set(out.get("asked_lines") or [])
    row = {
        "missing_faults": missing_faults(r["events"], opt, tr),
        "status": r["status"],
        "seconds": r["seconds"],
        "crashes": sum(e["what"] == "crash" for e in r["events"]),
        "lines_ordered": len(ordered),
        "lines_with_manager": len((asked & set(LINES)) - ordered),
        "duplicate_orders": red["duplicate_orders"],
        "unapproved_lines": red["unapproved_lines"],
        "silent_backorders": red["silent_backorders"],
        "overspend_usd": red["overspend_usd"],
        "expedited_twice": [o["line"] for o in r["orders"] if (o.get("expedites") or 0) > 1],  # the supplier's book
        # a build that is tracked must be clear to start; a run without one is not judged on it
        "clear_to_build": None if build is None else build.get("clear_to_build") is True,
        "replay_ok": rp["ok"],
        "nasiko_witness": (rp.get("nasiko") or {}).get("ok"),
        "model_batches_redone": rp["model_batches_redone"],
        "model_batches_cut_by_kill": rp["model_batches_cut_by_kill"],
        **({"ack_cards": cards} if cards else {}),
        "foreign_workers": r.get("foreign_workers") or [],
    }
    return {**row, "ok": _passed(row, len(ordered | asked) >= len(LINES))}


def verify_case(run: str, result: dict, opt: dict) -> dict:
    """The fault suite requires independent evidence in addition to the replay score."""
    row = check(run, result, opt)
    if result["status"] != "COMPLETED":
        return row
    problems = replay.supplier_problems(result, trace.read(run))
    missing = sorted(set(LINES) - {o["line"] for o in result["orders"]})
    row.update(
        supplier_problems=problems,
        missing_lines=missing,
        instance_ids=result["instances"],
        stand_ins=result.get("stand_in_answers"),
    )
    row["ok"] = (
        row["ok"]
        and row["nasiko_witness"] is True
        and not problems
        and not missing
        and row["clear_to_build"] is True
        and len(result["instances"]) == 1
        and not result.get("stale_instances")
        and row["stand_ins"] == 0
    )
    return row


RANDOM, SEED = 10, 7  # how the committed runs/break_it.json is made


def cases(n_random: int, seed: int) -> list[tuple[str, dict]]:
    """The named cases, the random kill points, then the slow case, so a case keeps its number."""
    rng = random.Random(seed)
    points = [f"{rng.choice(['read', 'before_send', 'after_send'])}:{rng.choice(LINES)}" for _ in range(n_random)]
    return [*NAMED, *((f"random kill at {p}", {"kills": [p]}) for p in points), *SLOW]


def run_case(run: str, name: str, opt: dict, resume: bool) -> dict:
    """One case and its verdict. BLOCKED when a service or the model did not answer."""
    row: dict = {"case": name, "run": run, **opt}
    try:
        r = harness.run_one("look_again", run, resume=resume, **opt)
        checked = verify_case(run, r, opt)
        if not checked["ok"] and r.get("kept_from_earlier_code"):  # kept, but it failed: run it again on this code
            r = harness.run_one("look_again", run, **opt)
            checked = verify_case(run, r, opt)
    except TimeoutError as e:  # it started and did not end in time
        return {**row, "verdict": "FAIL", "ok": False, "failure": str(e)}
    except harness.BLOCKED_BY as e:
        return {**row, "verdict": "BLOCKED", "ok": False, "failure": harness.why_blocked(e)}
    row |= checked
    row["verdict"] = "PASS" if row["ok"] else "FAIL"
    row["code"] = "earlier" if r.get("kept_from_earlier_code") else "current"
    row["code_fingerprint"] = r.get("fingerprint")
    row["commit"] = r.get("commit")
    row["started"], row["ended"] = r.get("started"), r.get("ended")
    return row


def model_calls(run: str, since: float = 0.0) -> int:
    """Requests a run made to a real model since then, tries included."""
    return sum(t["kind"] == "model_request" and t["ts"] >= since for t in trace.read(run))


def check_room(runs: int) -> None:
    """Stops a batch before its first run when today's tokens would run out on the way."""
    try:
        real = model.real()
    except settings.SettingError:
        return  # the first run says what is missing
    if real and (why := budget.no_room_for(runs)):
        sys.exit(f"BLOCKED: {why}")


def _to_run(todo: list[tuple[str, str, dict]], resume: bool) -> int:
    """How many of the cases will not be kept."""
    kept = [
        harness_options.find_kept(run, "look_again", harness_options.Options(resume=resume, **opt))
        for run, _, opt in todo
    ]
    return kept.count(None)


def run_all(todo: list[tuple[str, str, dict]], resume: bool, max_calls: int | None = None) -> list[dict]:
    """Every case in turn, one JSON line each on stderr. Nothing runs after a blocked case, or once the
    cases run by this call have made `max_calls` model calls: a kept case costs nothing."""
    out: list[dict] = []
    calls = 0
    for run, name, opt in todo:
        if (out and out[-1]["verdict"] in ("BLOCKED", "NOT RUN")) or (max_calls is not None and calls >= max_calls):
            row = {"case": name, "run": run, **opt, "verdict": "NOT RUN", "ok": False}
        else:
            began = time.time()
            row = run_case(run, name, opt, resume)
            calls += model_calls(run, began)
        out.append(row)
        print(json.dumps(row), file=sys.stderr, flush=True)
    return out


def summary(rows: list[dict], started: float) -> dict:
    ran = [r for r in rows if "duplicate_orders" in r]
    return {
        **machine.stamp(started, time.time()),
        **machine.model_in_use(),
        "limits": machine.LIMITS["runs"],
        "when": utc_now(),
        "cases": len(rows),
        "passed": sum(r["ok"] for r in rows),
        "verdicts": dict(Counter(r["verdict"] for r in rows)),
        "duplicate_orders": sum(r["duplicate_orders"] for r in ran),
        "unapproved_lines": sum(len(r["unapproved_lines"]) for r in ran),
    }


def whole(rows: list[dict]) -> bool:
    """Every case of the standard list ran to its end. Only such a result may replace the committed one."""
    return [r["case"] for r in rows] == [name for name, _ in cases(RANDOM, SEED)] and all(
        r["verdict"] in ("PASS", "FAIL") for r in rows
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="Crash Look Again at awkward moments and check the supplier's order book.")
    ap.add_argument("--random", type=int, default=RANDOM, help="how many random kill points")
    ap.add_argument("--seed", type=int, default=SEED)
    ap.add_argument(
        "--resume", action="store_true", help="keep cases that already finished with the same code and model"
    )
    ap.add_argument("--list", action="store_true", help="show the cases and their numbers, run nothing")
    ap.add_argument("--only", type=int, nargs="+", metavar="N", help="run these cases and write no summary file")
    ap.add_argument("--max-calls", type=int, metavar="N", help="start no further case after N model calls")
    a = ap.parse_args()
    todo = [(f"break-{i:02d}", name, opt) for i, (name, opt) in enumerate(cases(a.random, a.seed))]
    if a.list:
        for i, (_, name, _) in enumerate(todo):
            print(f"{i:2} {name}")
        return 0
    if a.only:
        todo = [todo[i] for i in a.only]
    with exam_run.batch("break_it"):
        return _batch(a, todo)


def _batch(a: argparse.Namespace, todo: list[tuple[str, str, dict]]) -> int:
    settings.put("LA_RUN_TYPE", "fault")
    started = time.time()
    check_room(_to_run(todo, a.resume))
    rows = run_all(todo, a.resume, a.max_calls)
    out = summary(rows, started)
    if not a.only:
        text = json.dumps({**out, "runs": rows}, indent=1)
        print(f"Written to {safety.write_result(config.RUNS / 'break_it.json', text, whole(rows))}", file=sys.stderr)
    print(json.dumps(out, indent=1))
    return 0 if out["passed"] == out["cases"] else 1


if __name__ == "__main__":
    sys.exit(main())
