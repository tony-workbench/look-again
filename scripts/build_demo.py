"""Freeze the recorded runs into the static demo (demo/): no server, no keys, no services.

Every number in demo/data comes from runs/*/result.json, runs/*/trace.jsonl,
runs/*/catalyst.json (Diagrid's record), runs/*/nasiko.json (Nasiko's record) and the Relate
store of those runs, read through the same code the live web UI uses.

  python scripts/build_demo.py          # needs Relate up (scripts/stack.sh): the manager's card is read from it
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from collections.abc import Callable, Collection
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from lookagain import config, rules  # noqa: E402
from lookagain.web import app  # noqa: E402
from scripts.demo_approvals import approvals  # noqa: E402
from scripts.demo_apps import apps  # noqa: E402
from scripts.demo_letters import letters  # noqa: E402
from scripts.demo_records import AGENT_ORDER, ask_card, load_trace, saved  # noqa: E402

OUT = ROOT / "demo"
DATA = OUT / "data"
RUNS = ["s0-scratch", "s0-plain", "s0-reapprove", "s0-look_again"]
MAIN = "s0-look_again"


# The demo shows no calendar date and no time of day: absolute timestamps and dates are dropped
# here (durations and times counted from the run's start stay). tests/test_demo_data.py checks it.
DATED = {
    "ts",
    "date",
    "createdAt",
    "startAt",
    "endAt",
    "created",
    "expires",
    "asked_at",
    "when",
    "window",
    "lastUpdatedAt",
}
ISO = re.compile(r"\d{4}-\d{2}-\d{2}")


def scrub(obj: object) -> object:
    if isinstance(obj, dict):
        return {k: scrub(v) for k, v in obj.items() if k not in DATED}
    if isinstance(obj, list):
        return [scrub(v) for v in obj]
    if isinstance(obj, str) and ISO.search(obj):
        return ISO.sub("(date)", obj)
    if isinstance(obj, float) and 1.5e9 < obj < 2.2e9:  # an epoch timestamp under another name
        return None
    return obj


def dump(name: str, obj: object) -> None:
    (DATA / name).write_text(json.dumps(scrub(json.loads(json.dumps(obj, default=str))), separators=(",", ":")))


def story(run: str) -> dict:
    """The look_again run as a timeline for the guided player."""
    r = json.loads((config.RUNS / run / "result.json").read_text())
    tr = load_trace(run)
    t0 = r["events"][0]["ts"]
    rel = lambda ts: round(ts - t0, 3)  # noqa: E731
    ev = [{**{k: v for k, v in e.items() if k != "ts"}, "t": rel(e["ts"])} for e in r["events"]]
    crash = next(e for e in r["events"] if e["what"] == "crash")["ts"]
    restart = next(e for e in r["events"] if e["what"] == "restart")["ts"]
    sent = {}
    for s in tr:
        if s["kind"] == "step" and s["name"] == "submit_order" and s["line"] not in sent:
            sent[s["line"]] = rel(s["ts"])
    before = [s for s in tr if s["ts"] < crash]
    after = [s for s in tr if s["ts"] >= restart]
    first_after = [
        {"t": rel(s["ts"]), **{k: s.get(k) for k in ("kind", "name", "line", "reason")}}
        for s in after
        if s["kind"] != "kept"
    ][:4]
    reasons_after = Counter(s.get("reason") for s in after if s.get("reason"))
    kept = sum(1 for s in after if s["kind"] == "kept")
    retries = [s for s in before if s["kind"] == "retry"]
    out = r["output"]
    asks = r["manager"]
    l131 = next(a for a in asks if a.get("event") == "decision")
    card = ask_card(l131["ask"])
    return {
        "run": run,
        "instance": r["instances"][0],
        "boots": r["boots"],
        "po": r["po"],
        "events": ev,
        "sent": sent,
        "crash_line": 123,
        "before": {
            "distributor_calls": sum(1 for s in before if s["kind"] == "tool"),
            "relate_queries": sum(1 for s in before if s["kind"] == "relate"),
            "orders_recorded": sum(1 for s in before if s["kind"] == "relate" and s["name"] == "order_complete"),
            "rate_limit_retries": len(retries),
            "rate_limit_lines": sorted({s["line"] for s in retries if s["line"]}),
            "model_calls": sum(1 for s in before if s["kind"] == "model"),
            "model_chars": sum(
                (s.get("prompt_chars") or 0) + (s.get("answer_chars") or 0) for s in before if s["kind"] == "model"
            ),
        },
        "after": {
            "kept_steps": kept,
            "first": first_after,
            "reasons": dict(reasons_after),
            "distributor_calls": sum(1 for s in after if s["kind"] == "tool"),
            "relate_queries": sum(1 for s in after if s["kind"] == "relate"),
            "model_calls": sum(1 for s in after if s["kind"] == "model"),
            "model_chars": sum(
                (s.get("prompt_chars") or 0) + (s.get("answer_chars") or 0) for s in after if s["kind"] == "model"
            ),
        },
        "approvals": [
            {
                "event": a["event"],
                "lines": len(a["lines"]),
                "answer": a["answer"],
                "t": rel(a["ts"]),
                "waited": round(a["ts"] - a["asked_at"], 2),
            }
            for a in asks
        ],
        "card131": card,
        "rules": decided(tr, (123, 131, 140)),
        "results": {k: out["results"][k] for k in ("123", "131", "140")},
        "orders": [
            {
                k: o[k]
                for k in (
                    "order_id",
                    "line",
                    "dist",
                    "qty",
                    "unit_price",
                    "charged_unit_price",
                    "backorder",
                    "customer_ref",
                )
            }
            for o in r["orders"]
            if o["line"] in (123, 131, 140)
        ],
        "output": {k: v for k, v in out.items() if k not in ("results", "build")},
        "package": next(
            (
                {
                    k: s.get(k)
                    for k in ("package", "lines", "compared_lines", "sole_source_lines", "saved_vs_next_offer_usd")
                }
                for s in tr
                if s["kind"] == "step" and s["name"] == "approval_package"
            ),
            None,
        ),
        "build": (
            {
                k: (out.get("build") or {}).get(k)
                for k in ("clear_to_build", "weeks_checked", "start_week_planned", "start_week", "bikes_buildable")
            }
            | {
                "replans": [
                    {k: x.get(k) for k in ("line", "decision", "approvers", "extra_usd")}
                    | {"paid": sum(1 for e in x.get("expedite") or [] if e.get("how") in ("sent", "found_by_lookup"))}
                    for x in ((out.get("build") or {}).get("replans") or {}).values()
                ]
            }
        )
        if out.get("build")
        else None,
        "status": r["status"],
        "seconds": r["seconds"],
    }


def decided(tr: list[dict], lines: Collection[int]) -> dict:
    """Rulegate's decisions on these lines, in order, with each rule's words and where they are written,
    and the changes it was told about."""
    text = {r["id"]: {"text": r["text"], "at": f"policy/purchasing.md:{r['line']}"} for r in rules.RULESET["rules"]}
    out = {}
    for t in tr:
        if t["kind"] == "rules" and t.get("line") in lines:
            x = out.setdefault(str(t["line"]), {"checks": [], "changes": []})
            if t["name"] == "check":
                x["checks"].append(
                    {
                        "kind": t["act_kind"],
                        "decision": t["decision"],
                        "first": t.get("first") or [],
                        "rules": [{"id": i, **text[i]} for i in t.get("rules") or []]
                        + [{"id": i, **text[i]} for i in t.get("guides") or []],
                    }
                )
            elif t["act_kind"].startswith(("offer.", "approval.")):
                x["changes"].append(t.get("text"))
    return out


def replay(run: str) -> dict:
    """Running totals at the end of each step of the visual replay, counted from the run's
    own trace (child workflows included), plus the IDs each step points at."""
    r = json.loads((config.RUNS / run / "result.json").read_text())
    tr = sorted(load_trace(run), key=lambda s: s["ts"])
    ev = {e["what"]: e["ts"] for e in r["events"]}
    crash, restart, fin = ev["crash"], ev["restart"], ev["finished"]

    def times(pred: Callable[[dict], bool], default: float | None) -> list[float]:
        found = [s["ts"] for s in tr if pred(s)] or ([] if default is None else [default])
        if not found:
            raise ValueError(f"{run} has no record of a step the replay shows")
        return found

    def first(pred: Callable[[dict], bool], default: float | None = None) -> float:
        return times(pred, default)[0]

    def last(pred: Callable[[dict], bool], default: float | None = None) -> float:
        return max(times(pred, default))

    decision = next(m for m in r["manager"] if m.get("event") == "decision")
    ends = {
        "bom": first(lambda s: s["kind"] == "model") - 1e-6,
        "draft": last(lambda s: s["kind"] == "model" and s["name"] == "match_lines"),
        "approve": first(lambda s: s["kind"] == "step" and s["name"] == "submit_order") - 1e-6,
        "order": crash,
        "kill": crash,
        "world": crash,
        "restart": first(
            lambda s: s["ts"] >= restart and s.get("line") == 123 and s["kind"] in ("relate", "tool", "step"), restart
        )
        - 1e-6,
        "line123": first(lambda s: s["ts"] >= restart and s.get("line") == 123 and s["kind"] == "repair", restart),
        "reads": first(lambda s: s["name"] == "mcp_read_why", fin) - 1e-6,
        "ask131": last(
            lambda s: s.get("line") == 131 and s["kind"] == "step" and s["name"] == "submit_order", decision["ts"]
        ),
        "finish": fin,
        "done": fin,
    }
    prev = 0.0
    for k in ends:  # steps overlap in time (the replay goes on while line 123 is looked up): keep totals rising
        ends[k] = prev = max(ends[k], prev)

    def at(ts: float) -> dict:
        sl = [s for s in tr if s["ts"] <= ts]
        model = [s for s in sl if s["kind"] == "model"]
        return {
            "orders": len(
                {
                    s["line"]
                    for s in sl
                    if (s["kind"] == "relate" and s["name"] == "order_complete")
                    or (s["kind"] == "repair" and s["name"] == "merge_half_record")
                }
            ),
            "supplier": sum(1 for s in sl if s["kind"] == "tool"),
            "relate": sum(1 for s in sl if s["kind"] == "relate"),
            "model_calls": len(model),
            "tokens_in": sum(s.get("input_tokens") or 0 for s in model),
            "tokens_out": sum(s.get("output_tokens") or 0 for s in model),
            "spans": len(sl),
            "errors": sum(
                1
                for s in sl
                if str(s.get("status", "ok")).startswith("error") or s.get("reason") in ("RATE_LIMIT", "TIMEOUT")
            ),
            "kept": sum(1 for s in sl if s["kind"] == "kept"),
            "repairs": sum(1 for s in sl if s["kind"] == "repair"),
        }

    steps = {k: at(v) for k, v in ends.items()}
    kept_total = sum(1 for s in tr if s["kind"] == "kept")
    for k in list(ends)[list(ends).index("restart") :]:  # the replay runs alongside the first new steps
        steps[k]["kept"] = kept_total
    o123 = next(
        (
            s
            for s in tr
            if s["ts"] >= restart and s.get("line") == 123 and s["kind"] == "step" and "lookup" in s["name"]
        ),
        None,
    )
    nas = saved(run, "nasiko.json") or {}
    cat = saved(run, "catalyst.json") or {}
    return {
        "run": run,
        "instance": r["instances"][0],
        "boots": r["boots"],
        "po": r["po"],
        "seconds": {k: round(v - ev["start"], 1) for k, v in ends.items()},
        "clock": {
            "crash": round(crash - ev["start"], 2),
            "restart": round(restart - ev["start"], 2),
            "first_after": round(first(lambda s: s["ts"] >= restart and s["kind"] != "kept", restart) - ev["start"], 2),
            "end": round(fin - ev["start"], 2),
            "time_scale": r.get("time_scale"),
        },
        "steps": steps,
        "lookup123": {k: o123.get(k) for k in ("name", "reason", "status", "order_id")} if o123 else None,
        "decision": {"answer": decision.get("answer"), "waited_s": round(decision["ts"] - decision["asked_at"], 1)},
        "catalyst": {"events": cat.get("event_count"), "status": (cat.get("execution") or {}).get("status")},
        "nasiko": next(iter(nas.get("runs", {}).values()), None),
    }


def flow(run: str) -> dict:
    """The workflow map: each step of the run with one count from its own records, the
    service that did it, and the checks sent to a person; then the proof that the agent kept to the
    workflow (the replay check) and a Stop pressed in a break_it case (Dapr pause and resume)."""
    from lookagain import replay as rp

    r = json.loads((config.RUNS / run / "result.json").read_text())
    tr = sorted(load_trace(run), key=lambda s: s["ts"])
    ev = {e["what"]: e["ts"] for e in r["events"]}
    crash, restart = ev["crash"], ev["restart"]
    n = lambda pred: sum(1 for s in tr if pred(s))  # noqa: E731
    model = lambda name: [s for s in tr if s["kind"] == "model" and s["name"] == name]  # noqa: E731

    def by_model(name: str) -> list[str]:  # the services a model step really went through, from its spans
        ms = model(name)
        return (["crewai"] if any(m.get("agent") for m in ms) else []) + (
            ["nasiko"] if any(m.get("provider") == "nasiko" for m in ms) else []
        )

    acks = next((s for s in tr if s["kind"] == "repair" and s["name"] == "sort_dedupe_acks"), {})
    pubsub = acks.get("arrived_by") == "pubsub"
    gate = ["rulegate"] if n(lambda s: s["kind"] == "rules" and s["name"] == "check") else []
    signed = [m for m in r["manager"] if m.get("event") in ("po_approval", "director_approval")]
    pkg = next((s for s in tr if s["kind"] == "step" and s["name"] == "approval_package"), None)
    build = (r["output"] or {}).get("build") or {}
    late = list((build.get("replans") or {}).values())
    nodes = [
        {
            "id": "read",
            "kind": "auto",
            "label": "Read offers",
            "by": ["diagrid", "relate"],
            "unit": "lines read",
            "n": len(
                {
                    s["line"]
                    for s in tr
                    if s["kind"] == "tool" and s["name"] == "read_offer:approval" and str(s.get("status")) == "200"
                }
            ),
            "durable": "activities fanned out (when_all), retry policy",
        },
        {
            "id": "match",
            "kind": "auto",
            "label": "Match lines",
            "n": len(model("match_lines")),
            "unit": "batches",
            "by": by_model("match_lines"),
            "durable": "one activity per batch",
        },
        *(
            [
                {
                    "id": "package",
                    "kind": "auto",
                    "label": "Approval package",
                    "n": pkg.get("compared_lines"),
                    "unit": "lines with offers compared",
                    "by": ["relate"],
                    "durable": "activity, kept in the history",
                }
            ]
            if pkg
            else []
        ),
        {
            "id": "approve",
            "kind": "person",
            "label": "Manager approves",
            "n": len(signed),
            "unit": "sign-offs (" + ", ".join(m["event"].split("_")[0].replace("po", "manager") for m in signed) + ")",
            "by": ["relate"] + gate,
            "durable": "external event raced against durable timers",
        },
        {
            "id": "order",
            "kind": "auto",
            "label": "Order line by line",
            "unit": "sent before the cut",
            "by": ["diagrid"] + gate + ["relate"],
            "n": n(lambda s: s["kind"] == "step" and s["name"] == "submit_order" and s["ts"] < crash),
            "durable": "activity per order, no blind retry",
        },
        {
            "id": "crash",
            "kind": "fail",
            "label": "Computer goes down",
            "n": 1,
            "unit": "worker killed (SIGKILL)",
            "by": [],
            "durable": "the history is kept by Catalyst",
        },
        {
            "id": "resume",
            "kind": "auto",
            "label": "Resume from history",
            "n": n(lambda s: s["kind"] == "kept"),
            "unit": "steps kept",
            "by": ["diagrid"],
            "durable": "replay from history",
        },
        {
            "id": "lookup",
            "kind": "auto",
            "label": "Look up line 123",
            "by": gate + ["diagrid"],
            "n": n(lambda s: s["kind"] == "step" and s["name"] == "lookup_order" and s.get("line") == 123),
            "unit": "lookup, not resent",
            "durable": "activity",
        },
        {
            "id": "card",
            "kind": "person",
            "label": "Card to manager",
            "n": r["output"]["results"]["131"].get("decision"),
            "unit": "chosen for line 131",
            "by": gate + (["relate"] if n(lambda s: s["name"] == "mcp_read_why") else []) + by_model("ask_card"),
            "where": "phone inbox",
            "durable": "child workflow, external event",
        },
        {
            "id": "acks",
            "kind": "auto",
            "label": "Supplier confirms",
            "n": (r["output"].get("reconcile") or {}).get("acks"),
            "unit": "acks by pub/sub" if pubsub else "acks",
            "by": (["diagrid"] if pubsub else []) + by_model("read_ack"),
            "durable": "pub/sub into an activity" if pubsub else "asked of the supplier in an activity",
        },
        {
            "id": "done",
            "kind": "auto",
            "label": "Done",
            "n": len(
                {s["line"] for s in tr if s["kind"] == "relate" and s["name"] == "order_complete"}
                | {s["line"] for s in tr if s["kind"] == "repair" and s["name"] == "merge_half_record"}
            ),
            "unit": "of 161 lines",
            "by": ["diagrid"],
            "durable": "the workflow's output",
        },
        *(
            [
                {
                    "id": "track",
                    "kind": "auto",
                    "label": "Follow deliveries",
                    "n": build.get("weeks_checked"),
                    "unit": "weekly looks",
                    "by": ["diagrid", "relate"],
                    "durable": "child workflow, durable timer, continue-as-new",
                },
                {
                    "id": "late",
                    "kind": "person",
                    "label": "Late part: one card",
                    "n": len(late),
                    "unit": "parts: " + ", ".join(sorted({x.get("decision") or "?" for x in late}))
                    if late
                    else "parts late",
                    "by": gate + by_model("ask_card"),
                    "where": "phone inbox",
                    "durable": "child workflow per part, external event",
                },
                {
                    "id": "build",
                    "kind": "auto",
                    "label": "Clear to build",
                    "n": build.get("bikes_buildable"),
                    "unit": f"bikes, start in week {build.get('start_week')}",
                    "by": ["diagrid"],
                    "durable": "result returned to the parent workflow",
                },
            ]
            if build
            else []
        ),
    ]
    checks = n(lambda s: s["kind"] == "rules" and s["name"] == "check")
    chk = rp.check(run, witness=True, saved=True)
    witness = chk["nasiko"]
    discrepancies = rp.supplier_problems(r, tr)
    if not chk["ok"] or witness.get("ok") is not True or discrepancies:
        raise ValueError(
            f"Cannot publish run {run}, it failed its replay check: {witness.get('why') or discrepancies or 'replay failed'}"
        )
    # Bind the two sides of the interruption to one supplier receipt and two real worker boots.
    line = int(next(e["point"] for e in r["events"] if e["what"] == "crash").split(":")[1])
    (receipt,) = [o for o in r["orders"] if o["line"] == line]
    (sent,) = [
        t
        for t in tr
        if t["kind"] == "step"
        and t["name"] == "submit_order"
        and t.get("line") == line
        and t.get("order_id") == receipt["order_id"]
    ]
    lookup = next(
        t
        for t in tr
        if t["kind"] == "step"
        and t["name"] == "lookup_order"
        and t.get("line") == line
        and t.get("found") == 1
        and t["status"] == "ok"
        and t["ts"] >= restart
    )
    if sent["ts"] > crash or sent["boot"] == lookup["boot"] or len(r["instances"]) != 1:
        raise ValueError("Expected one workflow with a send and a lookup across two boots")
    proof = {
        "decisions": chk["decisions_checked"],
        "decisions_wrong": len(chk["decisions_wrong"]),
        "checks": checks,
        "records": chk["chain"]["records"],
        "chain_problems": len(chk["chain"]["problems"]),
        "orders": chk["orders_sent"],
        "not_covered": len(chk["orders_not_covered"]),
        "sent_twice": len(chk["sent_twice"]),
        "instance": r["instances"][0],
        "boots": len(r["boots"]),
        "nasiko_records": witness["in_nasiko"],
        "receipt": {
            "line": line,
            "order_id": receipt["order_id"],
            "sent_by": sent["boot"],
            "found_by": lookup["boot"],
            "lookup_delay": round(lookup["ts"] - crash, 2),
        },
        "ok": chk["ok"],
    }
    stop = None
    bi = saved("", "break_it.json") or {}
    case = next((c for c in bi.get("runs", []) if "line 131" in c["case"] and "Stop" in c["case"]), None)
    if case and (config.RUNS / case["run"] / "trace.jsonl").exists():
        st = load_trace(case["run"])
        p = next((s for s in st if s["kind"] == "safety" and s["name"] == "dapr_paused"), None)
        q = next((s for s in st if s["kind"] == "safety" and s["name"] == "dapr_resumed"), None)
        if p:
            stop = {
                "case": case["case"],
                "run": case["run"],
                "paused": len(p.get("ids") or []) or p.get("instances"),
                "resumed": (q or {}).get("instances"),
                "held_s": round(q["ts"] - p["ts"], 1) if q else None,
                "ok": case.get("ok"),
                "duplicates": case.get("duplicate_orders"),
                "unapproved": len(case.get("unapproved_lines") or []),
            }
    return {
        "run": run,
        "nodes": nodes,
        "proof": proof,
        "stop": stop,
        "watch": watch(run, r, {x["id"]: x["n"] for x in nodes}),
    }


def watch(run: str, r: dict, steps: dict) -> dict:
    """Where a person sees the run while it goes: Catalyst's record of the instance, and Nasiko's trace and cost."""
    cat, nas = saved(run, "catalyst.json") or {}, saved(run, "nasiko.json") or {}
    main = (nas.get("runs") or {}).get(r["instances"][0]) or {}
    router = (main.get("nasiko_recorded") or {}).get("router") or {}
    agents = sorted((router.get("by_agent") or {}).items(), key=lambda kv: AGENT_ORDER.get(kv[0], 9))

    def side(when: str) -> dict:  # Nasiko's own router record of the model calls on one side of the kill
        x = router.get(when) or {}
        return {
            "calls": x.get("calls"),
            "tokens": (x.get("input_tokens") or 0) + (x.get("output_tokens") or 0),
            "agents": {a: v[when]["calls"] for a, v in agents if a != "no agent" and v[when]["calls"]},
        }

    return {
        "catalyst": {
            "instance": r["instances"][0],
            "status": (cat.get("execution") or {}).get("status"),
            "events": cat.get("event_count"),
            "workers": len(r["boots"]),
        },
        "nasiko": {
            "spans": main.get("spans"),
            "tokens": main.get("tokens"),
            "usd": (router.get("all") or {}).get("cost_usd"),
            "estimated": bool((nas.get("router_cost") or {}).get("cost_estimated")),
            "before": side("before_kill"),
            "after": side("after_kill"),
            "kept": steps.get("resume"),
            "lookups": steps.get("lookup"),
            "budget": {k: (r.get("tokens") or {}).get(k) for k in ("total", "budget")},
        },
    }


def _cypher(name: str) -> str:
    """One of Rulegate's gate queries as it ships in the installed package, without its comment lines."""
    import rulegate

    text = (Path(rulegate.__file__).parent / "queries" / "gate" / f"{name}.cypher").read_text()
    return "\n".join(x for x in text.splitlines() if x.strip() and not x.lstrip().startswith("//"))


def gate(run: str) -> dict:
    """Why Rulegate answered as it did on lines 123 and 131, as the walk through its graph, the query
    that walks it, and what changes without each rule (lookagain/whatif.py on the run, and the tries of
    lookagain/attacks.py that get through)."""
    from rulegate import gate as rg

    from lookagain import attacks, whatif

    tr = load_trace(run)
    db = rules.connect(":memory:")
    walks = {}
    for t in tr:
        if t["kind"] != "rules":
            continue
        if t["name"] == "note":
            rules.note(db, t["act_kind"], t["target"], t.get("text") or "")
            continue
        if t.get("decision") != "do_first" or str(t.get("line")) in walks or t.get("line") not in (123, 131):
            continue
        need, rid = t["first"][0], t["rules"][0]
        row = rg.prerequisite(db, rules.SESSION, need, t["target"]) or {}
        walks[str(t["line"])] = {
            "action": t["act_kind"],
            "target": t["target"],
            "rule": rid,
            "rule_at": f"policy/purchasing.md:{rules.cite(rid)['line']}",
            "needs": need,
            "found": row.get("done_by"),
            "stale_by": [x for x in row.get("changed_by") or [] if x],
            "first": t.get("first"),
        }
    res = attacks.run()
    stops = [r for r in res["gate"] if r["want"] == "stop"]
    rows = []
    for rid in whatif.RULE_IDS:
        f = whatif.flipped(run, rid)
        rows.append(
            {
                "rule": rid,
                "flips": f["flips"],
                "notes_lost": f["summary_notes_lost"],
                "checks": f["checks"],
                "tries_through": len(attacks.through_without(rid)),
            }
        )
    return {
        "walks": walks,
        "cypher": {"applicable": _cypher("applicable"), "prerequisite": _cypher("prerequisite_done")},
        "without": rows,
        "tries": len(stops),
        "stopped": sum(r["ok"] for r in stops),
        "not_caught": sum(1 for r in res["obeying_model"] if r.get("not_caught")),
    }


def main() -> int:
    DATA.mkdir(parents=True, exist_ok=True)
    c = TestClient(app, base_url=f"http://127.0.0.1:{config.WEB_PORT}", client=("127.0.0.1", 1))
    get = lambda u: c.get(u).raise_for_status().json()  # noqa: E731
    dump("scoreboard.json", get("/api/scoreboard"))
    for run in RUNS:
        dump(f"board__{run}.json", get(f"/api/board/{run}"))
    dump("story.json", story(MAIN))
    dump("replay.json", replay(MAIN))
    dump("flow.json", flow(MAIN))
    dump("apps.json", apps(MAIN))
    why = get(f"/api/why/{MAIN}/131")["why"]  # Relate's walk for the one question
    dump("why__131.json", why)
    dump("approvals.json", approvals(MAIN, why))
    dump("gate.json", gate(MAIN))
    dump("letters.json", letters())
    print("wrote", sorted(p.name for p in DATA.iterdir()))
    print("bytes", sum(p.stat().st_size for p in OUT.rglob("*") if p.is_file()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
