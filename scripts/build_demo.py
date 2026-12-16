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
from collections.abc import Collection
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from lookagain import config, graph, rules  # noqa: E402
from lookagain.web import app  # noqa: E402

# rule id -> its number in policy/purchasing.md (the "N." that starts the line the rule names)
_md = (Path(__file__).resolve().parents[1] / "policy/purchasing.md").read_text().splitlines()
RULE_LINES = {x["id"]: int(_md[x["line"] - 1].split(".")[0])
              for x in json.loads((Path(__file__).resolve().parents[1] / "policy/purchasing.json").read_text())["rules"]}

OUT = ROOT / "demo"
DATA = OUT / "data"
RUNS = ["s0-scratch", "s0-plain", "s0-reapprove", "s0-look_again"]
MAIN = "s0-look_again"


AGENT_ORDER = {"Line matcher": 0, "Acknowledgement reader": 1, "Card writer": 2}   # the order they work in a run

# The demo shows no calendar date and no time of day: absolute timestamps and dates are dropped
# here (durations and times counted from the run's start stay). tests/test_demo_data.py checks it.
DATED = {"ts", "date", "createdAt", "startAt", "endAt", "created", "expires", "asked_at", "when", "window",
         "lastUpdatedAt"}
ISO = re.compile(r"\d{4}-\d{2}-\d{2}")


def scrub(obj: object) -> object:
    if isinstance(obj, dict):
        return {k: scrub(v) for k, v in obj.items() if k not in DATED}
    if isinstance(obj, list):
        return [scrub(v) for v in obj]
    if isinstance(obj, str) and ISO.search(obj):
        return ISO.sub("(date)", obj)
    if isinstance(obj, float) and 1.5e9 < obj < 2.2e9:   # an epoch timestamp under another name
        return None
    return obj


def dump(name: str, obj: object) -> None:
    (DATA / name).write_text(json.dumps(scrub(json.loads(json.dumps(obj, default=str))), separators=(",", ":")))


def load_trace(run: str) -> list[dict]:
    return [json.loads(x) for x in (config.RUNS / run / "trace.jsonl").read_text().splitlines() if x.strip()]


def ask_card(ask_id: str) -> dict | None:
    rows = graph.run("MATCH (a:Ask {id: $id}) RETURN a.card AS card, a.by AS by, a.answer AS answer",
                     id=ask_id)
    if not rows:
        return None
    r = rows[0]
    return {"card": json.loads(r["card"]), "by": r["by"], "answer": json.loads(r["answer"] or "null")}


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
    first_after = [{"t": rel(s["ts"]), **{k: s.get(k) for k in ("kind", "name", "line", "reason")}}
                   for s in after if s["kind"] != "kept"][:4]
    reasons_after = Counter(s.get("reason") for s in after if s.get("reason"))
    kept = sum(1 for s in after if s["kind"] == "kept")
    retries = [s for s in before if s["kind"] == "retry"]
    out = r["output"]
    asks = r["manager"]
    l131 = next(a for a in asks if a.get("event") == "decision")
    card = ask_card(l131["ask"])
    return {
        "run": run, "instance": r["instances"][0], "boots": r["boots"], "po": r["po"],
        "events": ev, "sent": sent, "crash_line": 123,
        "before": {"distributor_calls": sum(1 for s in before if s["kind"] == "tool"),
                   "relate_queries": sum(1 for s in before if s["kind"] == "relate"),
                   "orders_recorded": sum(1 for s in before if s["kind"] == "relate" and s["name"] == "order_complete"),
                   "rate_limit_retries": len(retries),
                   "rate_limit_lines": sorted({s["line"] for s in retries if s["line"]}),
                   "model_calls": sum(1 for s in before if s["kind"] == "model"),
                   "model_chars": sum((s.get("prompt_chars") or 0) + (s.get("answer_chars") or 0) for s in before if s["kind"] == "model")},
        "after": {"kept_steps": kept, "first": first_after, "reasons": dict(reasons_after),
                  "distributor_calls": sum(1 for s in after if s["kind"] == "tool"),
                  "relate_queries": sum(1 for s in after if s["kind"] == "relate"),
                  "model_calls": sum(1 for s in after if s["kind"] == "model"),
                  "model_chars": sum((s.get("prompt_chars") or 0) + (s.get("answer_chars") or 0) for s in after if s["kind"] == "model")},
        "approvals": [{"event": a["event"], "lines": len(a["lines"]), "answer": a["answer"],
                       "t": rel(a["ts"]), "waited": round(a["ts"] - a["asked_at"], 2)} for a in asks],
        "card131": card,
        "rules": decided(tr, (123, 131, 140)),
        "results": {k: out["results"][k] for k in ("123", "131", "140")},
        "orders": [{k: o[k] for k in ("order_id", "line", "dist", "qty", "unit_price", "charged_unit_price",
                                      "backorder", "customer_ref")} for o in r["orders"] if o["line"] in (123, 131, 140)],
        "output": {k: v for k, v in out.items() if k not in ("results", "build")},
        "package": next(({k: s.get(k) for k in ("package", "lines", "compared_lines", "sole_source_lines",
                                                  "saved_vs_next_offer_usd")}
                         for s in tr if s["kind"] == "step" and s["name"] == "approval_package"), None),
        "build": ({k: (out.get("build") or {}).get(k) for k in ("clear_to_build", "weeks_checked", "start_week_planned",
                                                              "start_week", "bikes_buildable")}
                  | {"replans": [{k: x.get(k) for k in ("line", "decision", "approvers", "extra_usd")}
                                 | {"paid": sum(1 for e in x.get("expedite") or [] if e.get("how") in ("sent", "found_by_lookup"))}
                                 for x in ((out.get("build") or {}).get("replans") or {}).values()]})
                 if out.get("build") else None,
        "status": r["status"], "seconds": r["seconds"],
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
                x["checks"].append({"kind": t["act_kind"], "decision": t["decision"], "first": t.get("first") or [],
                                    "rules": [{"id": i, **text[i]} for i in t.get("rules") or []] +
                                             [{"id": i, **text[i]} for i in t.get("guides") or []]})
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
    first = lambda pred, default=None: next((s["ts"] for s in tr if pred(s)), default)  # noqa: E731
    last = lambda pred, default=None: max((s["ts"] for s in tr if pred(s)), default=default)  # noqa: E731
    decision = next(m for m in r["manager"] if m.get("event") == "decision")
    ends = {
        "bom": first(lambda s: s["kind"] == "model") - 1e-6,
        "draft": last(lambda s: s["kind"] == "model" and s["name"] == "match_lines"),
        "approve": first(lambda s: s["kind"] == "step" and s["name"] == "submit_order") - 1e-6,
        "order": crash, "kill": crash, "world": crash,
        "restart": first(lambda s: s["ts"] >= restart and s.get("line") == 123 and s["kind"] in ("relate", "tool", "step"), restart) - 1e-6,
        "line123": first(lambda s: s["ts"] >= restart and s.get("line") == 123 and s["kind"] == "repair", restart),
        "reads": first(lambda s: s["name"] == "mcp_read_why", fin) - 1e-6,
        "ask131": last(lambda s: s.get("line") == 131 and s["kind"] == "step" and s["name"] == "submit_order", decision["ts"]),
        "finish": fin, "done": fin,
    }
    prev = 0.0
    for k in ends:   # steps overlap in time (the replay goes on while line 123 is looked up): keep totals rising
        ends[k] = prev = max(ends[k], prev)

    def at(ts: float) -> dict:
        sl = [s for s in tr if s["ts"] <= ts]
        model = [s for s in sl if s["kind"] == "model"]
        return {"orders": len({s["line"] for s in sl if (s["kind"] == "relate" and s["name"] == "order_complete")
                               or (s["kind"] == "repair" and s["name"] == "merge_half_record")}),
                "supplier": sum(1 for s in sl if s["kind"] == "tool"),
                "relate": sum(1 for s in sl if s["kind"] == "relate"),
                "model_calls": len(model),
                "tokens_in": sum(s.get("input_tokens") or 0 for s in model),
                "tokens_out": sum(s.get("output_tokens") or 0 for s in model),
                "spans": len(sl),
                "errors": sum(1 for s in sl if str(s.get("status", "ok")).startswith("error")
                              or s.get("reason") in ("RATE_LIMIT", "TIMEOUT")),
                "kept": sum(1 for s in sl if s["kind"] == "kept"),
                "repairs": sum(1 for s in sl if s["kind"] == "repair")}
    steps = {k: at(v) for k, v in ends.items()}
    kept_total = sum(1 for s in tr if s["kind"] == "kept")
    for k in list(ends)[list(ends).index("restart"):]:   # the replay runs alongside the first new steps
        steps[k]["kept"] = kept_total
    o123 = next((s for s in tr if s["ts"] >= restart and s.get("line") == 123 and s["kind"] == "step"
                 and "lookup" in s["name"]), None)
    nas = _json(run, "nasiko.json") or {}
    cat = _json(run, "catalyst.json") or {}
    return {"run": run, "instance": r["instances"][0], "boots": r["boots"], "po": r["po"],
            "seconds": {k: round(v - ev["start"], 1) for k, v in ends.items()},
            "clock": {"crash": round(crash - ev["start"], 2), "restart": round(restart - ev["start"], 2),
                      "first_after": round(first(lambda s: s["ts"] >= restart and s["kind"] != "kept", restart) - ev["start"], 2),
                      "end": round(fin - ev["start"], 2), "time_scale": r.get("time_scale")},
            "steps": steps,
            "lookup123": {k: o123.get(k) for k in ("name", "reason", "status", "order_id")} if o123 else None,
            "decision": {"answer": decision.get("answer"), "waited_s": round(decision["ts"] - decision["asked_at"], 1)},
            "catalyst": {"events": cat.get("event_count"), "status": (cat.get("execution") or {}).get("status")},
            "nasiko": next(iter(nas.get("runs", {}).values()), None)}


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

    def by_model(name: str) -> list[str]:   # the services a model step really went through, from its spans
        ms = model(name)
        return (["crewai"] if any(m.get("agent") for m in ms) else []) + (["nasiko"] if any(m.get("provider") == "nasiko" for m in ms) else [])
    acks = next((s for s in tr if s["kind"] == "repair" and s["name"] == "sort_dedupe_acks"), {})
    pubsub = acks.get("arrived_by") == "pubsub"
    gate = ["rulegate"] if n(lambda s: s["kind"] == "rules" and s["name"] == "check") else []
    signed = [m for m in r["manager"] if m.get("event") in ("po_approval", "director_approval")]
    pkg = next((s for s in tr if s["kind"] == "step" and s["name"] == "approval_package"), None)
    build = (r["output"] or {}).get("build") or {}
    late = list((build.get("replans") or {}).values())
    nodes = [
        {"id": "read", "kind": "auto", "label": "Read offers", "by": ["diagrid", "relate"], "unit": "lines read",
         "n": len({s["line"] for s in tr if s["kind"] == "tool" and s["name"] == "read_offer:approval" and str(s.get("status")) == "200"}),
         "durable": "activities fanned out (when_all), retry policy"},
        {"id": "match", "kind": "auto", "label": "Match lines", "n": len(model("match_lines")), "unit": "batches",
         "by": by_model("match_lines"), "durable": "one activity per batch"},
        *([{"id": "package", "kind": "auto", "label": "Approval package", "n": pkg.get("compared_lines"),
            "unit": "lines with offers compared", "by": ["relate"], "durable": "activity, kept in the history"}] if pkg else []),
        {"id": "approve", "kind": "person", "label": "Manager approves", "n": len(signed),
         "unit": "sign-offs (" + ", ".join(m["event"].split("_")[0].replace("po", "manager") for m in signed) + ")", "by": ["relate"] + gate,
         "durable": "external event raced against durable timers"},
        {"id": "order", "kind": "auto", "label": "Order line by line", "unit": "sent before the cut", "by": ["diagrid"] + gate + ["relate"],
         "n": n(lambda s: s["kind"] == "step" and s["name"] == "submit_order" and s["ts"] < crash),
         "durable": "activity per order, no blind retry"},
        {"id": "crash", "kind": "fail", "label": "Computer goes down", "n": 1, "unit": "worker killed (SIGKILL)", "by": [],
         "durable": "the history is kept by Catalyst"},
        {"id": "resume", "kind": "auto", "label": "Resume from history", "n": n(lambda s: s["kind"] == "kept"),
         "unit": "steps kept", "by": ["diagrid"], "durable": "replay from history"},
        {"id": "lookup", "kind": "auto", "label": "Look up line 123", "by": gate + ["diagrid"],
         "n": n(lambda s: s["kind"] == "step" and s["name"] == "lookup_order" and s.get("line") == 123), "unit": "lookup, not resent",
         "durable": "activity"},
        {"id": "card", "kind": "person", "label": "Card to manager", "n": r["output"]["results"]["131"].get("decision"), "unit": "chosen for line 131",
         "by": gate + (["relate"] if n(lambda s: s["name"] == "mcp_read_why") else []) + by_model("ask_card"), "where": "phone inbox",
         "durable": "child workflow, external event"},
        {"id": "acks", "kind": "auto", "label": "Supplier confirms", "n": (r["output"].get("reconcile") or {}).get("acks"),
         "unit": "acks by pub/sub" if pubsub else "acks", "by": (["diagrid"] if pubsub else []) + by_model("read_ack"),
         "durable": "pub/sub into an activity" if pubsub else "asked of the supplier in an activity"},
        {"id": "done", "kind": "auto", "label": "Done", "n": len({s["line"] for s in tr if s["kind"] == "relate" and s["name"] == "order_complete"}
                                                          | {s["line"] for s in tr if s["kind"] == "repair" and s["name"] == "merge_half_record"}),
         "unit": "of 161 lines", "by": ["diagrid"], "durable": "the workflow's output"},
        *([{"id": "track", "kind": "auto", "label": "Follow deliveries", "n": build.get("weeks_checked"), "unit": "weekly looks",
            "by": ["diagrid", "relate"], "durable": "child workflow, durable timer, continue-as-new"},
           {"id": "late", "kind": "person", "label": "Late part: one card", "n": len(late),
            "unit": "parts: " + ", ".join(sorted({x.get("decision") or "?" for x in late})) if late else "parts late",
            "by": gate + by_model("ask_card"), "where": "phone inbox", "durable": "child workflow per part, external event"},
           {"id": "build", "kind": "auto", "label": "Clear to build", "n": build.get("bikes_buildable"),
            "unit": f"bikes, start in week {build.get('start_week')}", "by": ["diagrid"],
            "durable": "result returned to the parent workflow"}] if build else []),
    ]
    checks = n(lambda s: s["kind"] == "rules" and s["name"] == "check")
    chk = rp.check(run, witness=True, saved=True)
    witness = chk["nasiko"]
    discrepancies = rp.supplier_problems(r, tr)
    if not chk["ok"] or witness.get("ok") is not True or discrepancies:
        raise ValueError(f"Cannot publish unverified run {run}: {witness.get('why') or discrepancies or 'replay failed'}")
    # Bind the two sides of the interruption to one supplier receipt and two real worker boots.
    line = int(next(e["point"] for e in r["events"] if e["what"] == "crash").split(":")[1])
    receipt, = [o for o in r["orders"] if o["line"] == line]
    sent, = [t for t in tr if t["kind"] == "step" and t["name"] == "submit_order"
             and t.get("line") == line and t.get("order_id") == receipt["order_id"]]
    lookup = next(t for t in tr if t["kind"] == "step" and t["name"] == "lookup_order"
                  and t.get("line") == line and t.get("found") == 1 and t["status"] == "ok" and t["ts"] >= restart)
    if sent["ts"] > crash or sent["boot"] == lookup["boot"] or len(r["instances"]) != 1:
        raise ValueError("Expected one workflow with a send and a lookup across two boots")
    proof = {"decisions": chk["decisions_checked"], "decisions_wrong": len(chk["decisions_wrong"]), "checks": checks,
             "records": chk["chain"]["records"], "chain_problems": len(chk["chain"]["problems"]),
             "orders": chk["orders_sent"], "not_covered": len(chk["orders_not_covered"]),
             "sent_twice": len(chk["sent_twice"]), "instance": r["instances"][0], "boots": len(r["boots"]),
             "nasiko_records": witness["in_nasiko"], "receipt": {
                 "line": line, "order_id": receipt["order_id"], "sent_by": sent["boot"],
                 "found_by": lookup["boot"], "lookup_delay": round(lookup["ts"] - crash, 2)},
             "ok": chk["ok"]}
    stop = None
    bi = _json("", "break_it.json") or {}
    case = next((c for c in bi.get("runs", []) if "line 131" in c["case"] and "Stop" in c["case"]), None)
    if case and (config.RUNS / case["run"] / "trace.jsonl").exists():
        st = load_trace(case["run"])
        p = next((s for s in st if s["kind"] == "safety" and s["name"] == "dapr_paused"), None)
        q = next((s for s in st if s["kind"] == "safety" and s["name"] == "dapr_resumed"), None)
        if p:
            stop = {"case": case["case"], "run": case["run"], "paused": len(p.get("ids") or []) or p.get("instances"),
                    "resumed": (q or {}).get("instances"),
                    "held_s": round(q["ts"] - p["ts"], 1) if q else None, "ok": case.get("ok"),
                    "duplicates": case.get("duplicate_orders"), "unapproved": len(case.get("unapproved_lines") or [])}
    return {"run": run, "nodes": nodes, "proof": proof, "stop": stop,
            "watch": watch(run, r, {x["id"]: x["n"] for x in nodes})}


def watch(run: str, r: dict, steps: dict) -> dict:
    """Where a person sees the run while it goes: Catalyst's record of the instance, and Nasiko's trace and cost."""
    cat, nas = _json(run, "catalyst.json") or {}, _json(run, "nasiko.json") or {}
    main = (nas.get("runs") or {}).get(r["instances"][0]) or {}
    router = ((main.get("nasiko_recorded") or {}).get("router") or {})
    agents = sorted((router.get("by_agent") or {}).items(), key=lambda kv: AGENT_ORDER.get(kv[0], 9))

    def side(when: str) -> dict:   # Nasiko's own router record of the model calls on one side of the kill
        x = router.get(when) or {}
        return {"calls": x.get("calls"), "tokens": (x.get("input_tokens") or 0) + (x.get("output_tokens") or 0),
                "agents": {a: v[when]["calls"] for a, v in agents if a != "no agent" and v[when]["calls"]}}
    return {"catalyst": {"instance": r["instances"][0], "status": (cat.get("execution") or {}).get("status"),
                         "events": cat.get("event_count"), "workers": len(r["boots"])},
            "nasiko": {"spans": main.get("spans"), "tokens": main.get("tokens"),
                       "usd": (router.get("all") or {}).get("cost_usd"), "estimated": bool((nas.get("router_cost") or {}).get("cost_estimated")),
                       "before": side("before_kill"), "after": side("after_kill"),
                       "kept": steps.get("resume"), "lookups": steps.get("lookup"),
                       "budget": {k: (r.get("tokens") or {}).get(k) for k in ("total", "budget")}}}


def apps(run: str) -> list[dict]:
    """Proof of use, one entry per app: where the run used it, and what it holds for this run, read
    from the app's own record (Catalyst's history, Relate's graph, Nasiko's router) or, for
    Rulegate and CrewAI, from the spans they wrote into the run's trace."""
    from lookagain import target
    r = json.loads((config.RUNS / run / "result.json").read_text())
    tr = load_trace(run)
    inst, po = r["instances"][0], r["po"]
    out = []

    # Diagrid Catalyst: the workflow and its children, from Catalyst's own history
    def hist(iid):
        try:
            rec = target.catalyst_record(iid)
        except Exception:   # not signed in to Diagrid: only the record kept with the run
            rec = None
        return rec
    recs = {inst: _json(run, "catalyst.json") or hist(inst)}
    kept = _json(run, "catalyst-children.json") or {}   # saved before the store was purged
    kids = sorted({t["instance"] for t in tr if t.get("instance") and t["instance"] != inst})
    for k in kids:
        recs[k] = kept.get(k) or hist(k)
    have = {k: v for k, v in recs.items() if v}
    kinds = Counter(h["type"] for v in have.values() for h in v.get("history") or [])
    names = Counter((v.get("execution") or {}).get("name") for v in have.values())
    pubsub = any(t["kind"] == "repair" and t.get("arrived_by") == "pubsub" for t in tr)
    out.append({"id": "diagrid", "name": "Diagrid Catalyst", "source": "read from Catalyst: diagrid workflow get, for each instance",
                "used_for": ["runs the purchase as one durable workflow, and its child workflows",
                             "keeps the history a new worker resumes from"]
                + (["delivers the supplier's confirmations (pub/sub)", "holds the Stop switch (key-value store)"] if pubsub else [])
                + ["pauses and resumes every instance on Stop"],
                "holds": [["workflow instances read back", len(have)],
                          ["workflows", ", ".join(f"{n} ×{c}" if c > 1 else n for n, c in names.items() if n)],
                          ["status of the main instance", ((have.get(inst) or {}).get("execution") or {}).get("status")],
                          ["history events (main instance)", (have.get(inst) or {}).get("event_count")],
                          [f"activities completed (all {len(have)} instances)", kinds.get("TaskCompleted")],
                          [f"durable timers created / fired (all {len(have)} instances)", f"{kinds.get('TimerCreated', 0)} / {kinds.get('TimerFired', 0)}"],
                          [f"external events, a person's answer (all {len(have)} instances)", kinds.get("EventRaised")],
                          ["child workflows (instances read back)", len(have) - 1],
                          (["continued as new (weekly tracker)", kinds["ContinueAsNew"]] if kinds.get("ContinueAsNew") else
                           ["weekly tracker turns (counted in the trace)", sum(1 for t in tr if t["kind"] == "step" and t["name"] == "delivery_status")]),
                          ["workers on the same instance (the run's result.json)", len(r["boots"])],
                          ["confirmations by pub/sub", "yes" if pubsub else
                           ("no: the plan's monthly request quota had run out, so the buyer asked the supplier"
                            if any(t["name"] == "subscribe_acks" and "RESOURCE_EXHAUSTED" in str(t.get("why")) for t in tr)
                            else "no: the buyer asked the supplier")]]})

    # Relate: the run's memory, queried with Cypher
    rows = graph.run("MATCH (n) WHERE n.po = $po RETURN labels(n)[0] AS kind, count(*) AS n ORDER BY n DESC", po=po)
    linked = graph.run("MATCH (d:Decision {po: $po})-[:BY_RULE]->(rl:RuleLine) RETURN count(*) AS n", po=po)
    out.append({"id": "relate", "name": "Relate", "source": "read from Relate with the Cypher below",
                "used_for": ["the run's memory: parts list, offers read, approvals, orders begun and done, answers, deliveries",
                             "the approval package and each supplier's delivery record",
                             "Rulegate's history: every decision linked to the rule line it named",
                             "the red-line queries run after the run"],
                "holds": [[x["kind"], x["n"]] for x in rows] + [["decisions linked to a rule line", (linked or [{}])[0].get("n")]],
                "query": "MATCH (n) WHERE n.po = $po RETURN labels(n)[0] AS kind, count(*)"})

    # Rulegate: what it answered before each action, from its spans in the trace
    checks = [t for t in tr if t["kind"] == "rules" and t["name"] == "check"]
    notes = [t for t in tr if t["kind"] == "rules" and t["name"] == "note"]
    named = Counter(i for t in checks for i in (t.get("rules") or []) + (t.get("guides") or []))
    own = _json(run, "rulegate.json") or {}   # Rulegate's own store, read back (scripts/export_records.py)
    by_kind = Counter((t.get("act_kind") or "").split(".")[1] if "." in (t.get("act_kind") or "") else t.get("act_kind")
                    for t in checks)
    rule_ids = [n["props"].get("id") for n in own.get("nodes", []) if n["labels"][0] == "Rule"]
    out.append({"id": "rulegate", "name": "Rulegate", "source": "Rulegate's checks in the run's trace; its own store for the run (runs/<run>/rulegate.json); its order answers as saved in Relate",
                "used_for": ["decides every order, resend and expedite before it goes out (allow, do first, or block)",
                             "names the rule and the line of policy/purchasing.md it comes from"],
                "holds": [["checks before an action (trace)", len(checks)]]
                + [[f"  {k} checks", c] for k, c in by_kind.most_common()]
                + [[f"order answers in Relate: {x['decision'].replace('_', ' ')}", x["n"]] for x in graph.run(
                    "MATCH (d:Decision {po: $po}) RETURN d.decision AS decision, count(*) AS n ORDER BY n DESC", po=po)]
                + ([[f"rules in its store ({', '.join(str(i) for i in sorted(RULE_LINES.get(x, '?') for x in rule_ids))} of purchasing.md)",
                     len(rule_ids)],
                    ["facts it was told: approvals, reads, sends (store)", (own.get("counts") or {}).get("Action")],
                    ["incidents it holds (store)", (own.get("counts") or {}).get("Incident")]]
                   if own else [["facts noted (approvals, reads, answers)", len(notes)]])
                + [[f"rule {k}", c] for k, c in named.most_common(6)]})

    # CrewAI: the agents and their tasks, from the model spans they wrote
    calls = [t for t in tr if t["kind"] == "model" and t.get("agent")]
    by = Counter(t["agent"] for t in calls)
    tok = Counter()
    for t in calls:
        tok[t["agent"]] += (t.get("input_tokens") or 0) + (t.get("output_tokens") or 0)
    kept = config.RUNS / run / "crewai.jsonl"   # CrewAI's own CrewOutput for each task (lookagain/crew.py)
    if kept.exists():
        rows = [json.loads(x) for x in kept.read_text().splitlines() if x.strip()]
        by, tok = Counter(r["agent"] for r in rows), Counter()
        for r in rows:
            tok[r["agent"]] += r["token_usage"]["total_tokens"]
    out.append({"id": "crewai", "name": "CrewAI", "source": "CrewAI's own record of each task: its CrewOutput (task, agent, usage), in runs/<run>/crewai.jsonl" if kept.exists() else "the usage each CrewAI agent reported for its tasks",
                "used_for": ["each model job is one agent's task: pick offers, word the manager's cards, and read a confirmation"
                             + ("" if any("Acknowledgement" in a for a in by) else " (no confirmation needed one in this run)"),
                             "a task that finished is kept by the workflow; a cut-off one is done again, once"],
                "holds": [[f"{a}: tasks", n] for a, n in sorted(by.items(), key=lambda kv: AGENT_ORDER.get(kv[0], 9))]
                + [[f"{a}: tokens", tok[a]] for a in sorted(by, key=lambda a: AGENT_ORDER.get(a, 9))]})

    # Nasiko: the trace and the model router, as Nasiko itself recorded them
    nas = _json(run, "nasiko.json") or {}
    main = (nas.get("runs") or {}).get(inst) or {}
    rec = main.get("nasiko_recorded") or {}
    router = (rec.get("router") or {}).get("all") or {}
    spans = sum((v.get("spans") or 0) for v in (nas.get("runs") or {}).values())
    out.append({"id": "nasiko", "name": "Nasiko", "source": "read from Nasiko's API: its trace store and its LLM router's records",
                "used_for": ["keeps every step as a span, one trace across the crash", "routes every model call (LLM router) and prices it",
                             "serves the agents' memory reads (MCP gateway)", "is the witness the replay check compares the trace with"],
                "holds": [["spans kept (all instances)", spans or None], ["traces", len(nas.get("runs") or {}) or None],
                          ["model calls through the router", router.get("calls")],
                          ["tokens in / out", f"{router.get('input_tokens')} / {router.get('output_tokens')}" if router else None],
                          ["model cost (USD)", router.get("cost_usd")],
                          ["memory reads through the MCP gateway", (rec.get("gateway_requests") or {}).get("all")],
                          ["models", ", ".join(m.split("/")[-1] for m in (router and (rec.get("router") or {}).get("models") or []))]]})
    for a in out:
        a["holds"] = [h for h in a["holds"] if h[1] not in (None, "", "None / None")]
    return out


ASKED = {"po_approval": "The whole order", "director_approval": "Second signature: the whole order",
         "decision": "A changed line", "director_line": "Second signature: one line", "replan": "A late part"}
NOBODY = "break-13"   # the recorded break run where nobody answered: a reminder, then the deputy
BRAKE = "break-09"    # the recorded break run where a breaker pressed Stop, then the worker was killed
PRICED = "break-12"   # the recorded break run where the supplier confirmed line 150 above its approved price


def brakes() -> dict:
    """The five breakers with their limits (lookagain/safety.py), and the one that tripped in BRAKE:
    what happened, in seconds from that run's start."""
    from lookagain import safety
    r = _json(BRAKE, "result.json")
    t0 = r["events"][0]["ts"]
    why = next((x.get("why") for x in load_trace(BRAKE) if x["kind"] == "safety" and x.get("name") == "held" and x.get("why")), None)
    said = {"stop_pressed": "Stop pressed by the breaker", "crash": "computer goes down", "restart": "comes back",
            "resumed": "a person presses Resume", "finished": "order finished"}
    stop_at = next(e["ts"] for e in r["events"] if e["what"] == "stop_pressed")
    steps = [{"s": round(e["ts"] - t0, 1), "what": said[e["what"]] + (" (still stopped)" if e["what"] == "restart" and e["ts"] > stop_at else ""),
              "kind": e["what"]} for e in r["events"] if e["what"] in said and e["ts"] >= stop_at]
    by = next(e["by"] for e in r["events"] if e["what"] == "stop_pressed").split(":", 1)[1]
    line = int(why.split(":")[0].split()[-1]) if why and why.startswith("line ") else None
    return {"run": BRAKE, "tripped": by, "line": line, "steps": steps,
            "list": [{"id": "spend", "limit": "money ordered passes the money approved"},
                     {"id": "outside_approval", "limit": "an order outside its approval"},
                     {"id": "order_rate", "limit": f"more than {safety.MAX_ORDERS_PER_MINUTE} orders a minute"},
                     {"id": "supplier_errors", "limit": f"{safety.MAX_SUPPLIER_ERRORS} supplier calls in a row fail"},
                     {"id": "tokens", "limit": f"over {safety.MAX_TOKENS_PER_RUN:,} model tokens"}]}


def price_card() -> dict | None:
    """The card the manager got in PRICED when the supplier confirmed line 150 above its approval."""
    r = _json(PRICED, "result.json")
    m = next((m for m in r["manager"] if m["event"].startswith("ack_review_")), None)
    got = m and ask_card(m["ask"])
    if not got:
        return None
    c = got["card"]
    return {"run": PRICED, "line": m["lines"][0], "title": c["title"], "note": c.get("note"),
            "options": [{"id": o["id"], "text": o["text"], "extra_usd": o.get("extra_usd")} for o in c["options_full"]],
            "approved": c.get("approved"), "now": c.get("now"), "answer": m["answer"],
            "waited_s": round(m["ts"] - m["asked_at"], 1)}


def approvals(run: str, why: dict) -> dict:
    """The approvals of the main run, in order, in seconds from its start: who was asked what, who
    answered and how; the approval package; line 131's two scoped approvals; and, from the break run
    where nobody answered, the reminder and the deputy. The waits are the policy's (purchasing.json)."""
    from lookagain import rules
    r, tr = _json(run, "result.json"), load_trace(run)
    t0 = r["events"][0]["ts"]
    crash = next((e["ts"] - t0 for e in r["events"] if e["what"] == "crash"), None)
    pkg = next(x for x in tr if x["kind"] == "step" and x["name"] == "approval_package")
    extra = {x["line"]: x.get("extra_usd") for x in tr if x.get("name") == "save_replan"}
    asks = []
    for m in r["manager"]:
        ln = m["lines"][0] if len(m["lines"]) == 1 else None
        a = m["answer"]
        asks.append({"event": m["event"], "what": ASKED.get(m["event"], m["event"]), "line": ln,
                     "lines_n": len(m["lines"]), "asked_s": round(m["asked_at"] - t0, 1),
                     "waited_s": round(m["ts"] - m["asked_at"], 1), "by": a.get("by"),
                     "answer": a.get("option") or ("signed" if a.get("approve") else "not signed"),
                     **({"extra_usd": extra[ln]} if m["event"] == "director_line" and extra.get(ln) else {})})
    nb = _json(NOBODY, "result.json")
    late = []
    if nb:
        ntr = load_trace(NOBODY)
        for ev in ("po_approval", "director_approval"):
            made = next(x["ts"] for x in ntr if x.get("name") == "ask_create" and x.get("ask") == ev)
            got = next(m for m in nb["manager"] if m["event"] == ev)
            late.append({"what": ASKED[ev], "remind_s": round(next(x["ts"] for x in ntr if x.get("name") == "remind" and x.get("event") == ev) - made, 1),
                         "deputy_s": round(next(x["ts"] for x in ntr if x.get("name") == "escalate" and x.get("event") == ev) - made, 1),
                         "answered_s": round(got["ts"] - made, 1), "to": next(x.get("to") for x in ntr if x.get("name") == "escalate" and x.get("event") == ev),
                         "by": got["answer"].get("by")})
    lim = rules.RULESET["limits"]
    return {"crash_s": round(crash, 1) if crash else None, "asks": asks,
            "package": {k: pkg.get(k) for k in ("lines", "compared_lines", "sole_source_lines", "total_usd")},
            "line131": [{k: v for k, v in x.items() if k in ("version", "by", "qty", "unit_price", "decision", "backorder_ok")}
                        for x in (why.get("approvals") or [])],
            "nobody": late, "scale": r.get("human_scale"), "brakes": brakes(), "price": price_card(),
            "policy": {"remind_h": config.REMIND_AFTER_S / 3600, "deputy_h": config.ESCALATE_AFTER_S / 3600,
                       "expire_h": config.EXPIRE_AFTER_S / 3600, "approval_h": lim["approval_hours"],
                       "line_director_usd": config.LINE_DIRECTOR_LIMIT}}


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
        need = (t.get("first") or [None])[0]
        row = rg.prerequisite(db, rules.SESSION, need, t["target"]) or {}
        rid = (t.get("rules") or [None])[0]
        walks[str(t["line"])] = {"action": t["act_kind"], "target": t["target"], "rule": rid,
                                 "rule_at": f"policy/purchasing.md:{rules.cite(rid)['line']}", "needs": need,
                                 "found": row.get("done_by"), "stale_by": [x for x in row.get("changed_by") or [] if x],
                                 "first": t.get("first")}
    res = attacks.run()
    stops = [r for r in res["gate"] if r["want"] == "stop"]
    rows = []
    for rid in whatif.RULE_IDS:
        f = whatif.flipped(run, rid)
        rows.append({"rule": rid, "flips": f["flips"], "notes_lost": f["summary_notes_lost"], "checks": f["checks"],
                     "tries_through": len(attacks.through_without(rid))})
    return {"walks": walks, "cypher": {"applicable": _cypher("applicable"), "prerequisite": _cypher("prerequisite_done")},
            "without": rows, "tries": len(stops), "stopped": sum(r["ok"] for r in stops),
            "not_caught": sum(1 for r in res["obeying_model"] if r.get("not_caught"))}


def _json(run: str, name: str):
    p = config.RUNS / run / name
    return json.loads(p.read_text()) if p.exists() else None


def main() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    c = TestClient(app)
    get = lambda u: c.get(u).raise_for_status().json()  # noqa: E731
    dump("scoreboard.json", get("/api/scoreboard"))
    for run in RUNS:
        dump(f"board__{run}.json", get(f"/api/board/{run}"))
    dump("story.json", story(MAIN))
    dump("replay.json", replay(MAIN))
    dump("flow.json", flow(MAIN))
    dump("apps.json", apps(MAIN))
    why = get(f"/api/why/{MAIN}/131")["why"]   # Relate's walk for the one question
    dump("why__131.json", why)
    dump("approvals.json", approvals(MAIN, why))
    dump("gate.json", gate(MAIN))
    print("wrote", sorted(p.name for p in DATA.iterdir()))
    print("bytes", sum(p.stat().st_size for p in OUT.rglob("*") if p.is_file()))


if __name__ == "__main__":
    main()
