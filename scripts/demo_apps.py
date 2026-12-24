"""The demo's proof of use: what each service holds for the recorded run (part of scripts/build_demo.py)."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lookagain import config, graph  # noqa: E402
from scripts.demo_records import AGENT_ORDER, load_trace, saved  # noqa: E402

# rule id -> its number in policy/purchasing.md (the "N." that starts the line the rule names)
_md = (Path(__file__).resolve().parents[1] / "policy/purchasing.md").read_text().splitlines()
RULE_LINES = {
    x["id"]: int(_md[x["line"] - 1].split(".")[0])
    for x in json.loads((Path(__file__).resolve().parents[1] / "policy/purchasing.json").read_text())["rules"]
}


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
    def hist(iid: str) -> dict | None:
        try:
            return target.catalyst_record(iid)
        except Exception:  # not signed in to Diagrid: only the record kept with the run
            return None

    recs = {inst: saved(run, "catalyst.json") or hist(inst)}
    kept = saved(run, "catalyst-children.json") or {}  # saved before the store was purged
    kids = sorted({t["instance"] for t in tr if t.get("instance") and t["instance"] != inst})
    for k in kids:
        recs[k] = kept.get(k) or hist(k)
    have = {k: v for k, v in recs.items() if v}
    kinds = Counter(h["type"] for v in have.values() for h in v.get("history") or [])
    names = Counter((v.get("execution") or {}).get("name") for v in have.values())
    pubsub = any(t["kind"] == "repair" and t.get("arrived_by") == "pubsub" for t in tr)
    out.append(
        {
            "id": "diagrid",
            "name": "Diagrid Catalyst",
            "source": "read from Catalyst: diagrid workflow get, for each instance",
            "used_for": [
                "runs the purchase as one durable workflow, and its child workflows",
                "keeps the history a new worker resumes from",
            ]
            + (
                ["delivers the supplier's confirmations (pub/sub)", "holds the Stop switch (key-value store)"]
                if pubsub
                else []
            )
            + ["pauses and resumes every instance on Stop"],
            "holds": [
                ["workflow instances read back", len(have)],
                ["workflows", ", ".join(f"{n} ×{c}" if c > 1 else n for n, c in names.items() if n)],
                ["status of the main instance", ((have.get(inst) or {}).get("execution") or {}).get("status")],
                ["history events (main instance)", (have.get(inst) or {}).get("event_count")],
                [f"activities completed (all {len(have)} instances)", kinds.get("TaskCompleted")],
                [
                    f"durable timers created / fired (all {len(have)} instances)",
                    f"{kinds.get('TimerCreated', 0)} / {kinds.get('TimerFired', 0)}",
                ],
                [f"external events, a person's answer (all {len(have)} instances)", kinds.get("EventRaised")],
                ["child workflows (instances read back)", len(have) - 1],
                (
                    ["continued as new (weekly tracker)", kinds["ContinueAsNew"]]
                    if kinds.get("ContinueAsNew")
                    else [
                        "weekly tracker turns (counted in the trace)",
                        sum(1 for t in tr if t["kind"] == "step" and t["name"] == "delivery_status"),
                    ]
                ),
                ["workers on the same instance (the run's result.json)", len(r["boots"])],
                [
                    "confirmations by pub/sub",
                    "yes"
                    if pubsub
                    else (
                        "no: the plan's monthly request quota had run out, so the buyer asked the supplier"
                        if any(t["name"] == "subscribe_acks" and "RESOURCE_EXHAUSTED" in str(t.get("why")) for t in tr)
                        else "no: the buyer asked the supplier"
                    ),
                ],
            ],
        }
    )

    # Relate: the run's memory, queried with Cypher
    rows = graph.run("MATCH (n) WHERE n.po = $po RETURN labels(n)[0] AS kind, count(*) AS n ORDER BY n DESC", po=po)
    linked = graph.run("MATCH (d:Decision {po: $po})-[:BY_RULE]->(rl:RuleLine) RETURN count(*) AS n", po=po)
    out.append(
        {
            "id": "relate",
            "name": "Relate",
            "source": "read from Relate with the Cypher below",
            "used_for": [
                "the run's memory: parts list, offers read, approvals, orders begun and done, answers, deliveries",
                "the approval package and each supplier's delivery record",
                "Rulegate's history: every decision linked to the rule line it named",
                "the red-line queries run after the run",
            ],
            "holds": [[x["kind"], x["n"]] for x in rows]
            + [["decisions linked to a rule line", (linked or [{}])[0].get("n")]],
            "query": "MATCH (n) WHERE n.po = $po RETURN labels(n)[0] AS kind, count(*)",
        }
    )

    # Rulegate: what it answered before each action, from its spans in the trace
    checks = [t for t in tr if t["kind"] == "rules" and t["name"] == "check"]
    notes = [t for t in tr if t["kind"] == "rules" and t["name"] == "note"]
    named = Counter(i for t in checks for i in (t.get("rules") or []) + (t.get("guides") or []))
    own = saved(run, "rulegate.json") or {}  # Rulegate's own store, read back (scripts/export_records.py)
    by_kind = Counter(
        (t.get("act_kind") or "").split(".")[1] if "." in (t.get("act_kind") or "") else t.get("act_kind")
        for t in checks
    )
    rule_ids = [n["props"].get("id") for n in own.get("nodes", []) if n["labels"][0] == "Rule"]
    out.append(
        {
            "id": "rulegate",
            "name": "Rulegate",
            "source": "Rulegate's checks in the run's trace; its own store for the run (runs/<run>/rulegate.json); its order answers as saved in Relate",
            "used_for": [
                "decides every order, resend and expedite before it goes out (allow, do first, or block)",
                "names the rule and the line of policy/purchasing.md it comes from",
            ],
            "holds": [["checks before an action (trace)", len(checks)]]
            + [[f"  {k} checks", c] for k, c in by_kind.most_common()]
            + [
                [f"order answers in Relate: {x['decision'].replace('_', ' ')}", x["n"]]
                for x in graph.run(
                    "MATCH (d:Decision {po: $po}) RETURN d.decision AS decision, count(*) AS n ORDER BY n DESC", po=po
                )
            ]
            + (
                [
                    [
                        f"rules in its store ({', '.join(str(i) for i in sorted(RULE_LINES.get(x, '?') for x in rule_ids))} of purchasing.md)",
                        len(rule_ids),
                    ],
                    ["facts it was told: approvals, reads, sends (store)", (own.get("counts") or {}).get("Action")],
                    ["incidents it holds (store)", (own.get("counts") or {}).get("Incident")],
                ]
                if own
                else [["facts noted (approvals, reads, answers)", len(notes)]]
            )
            + [[f"rule {k}", c] for k, c in named.most_common(6)],
        }
    )

    # CrewAI: the agents and their tasks, from the model spans they wrote
    calls = [t for t in tr if t["kind"] == "model" and t.get("agent")]
    by = Counter(t["agent"] for t in calls)
    tok = Counter()
    for t in calls:
        tok[t["agent"]] += (t.get("input_tokens") or 0) + (t.get("output_tokens") or 0)
    kept = config.RUNS / run / "crewai.jsonl"  # CrewAI's own CrewOutput for each task (lookagain/crew.py)
    if kept.exists():
        rows = [json.loads(x) for x in kept.read_text().splitlines() if x.strip()]
        by, tok = Counter(r["agent"] for r in rows), Counter()
        for r in rows:
            tok[r["agent"]] += r["token_usage"]["total_tokens"]
    out.append(
        {
            "id": "crewai",
            "name": "CrewAI",
            "source": "CrewAI's own record of each task: its CrewOutput (task, agent, usage), in runs/<run>/crewai.jsonl"
            if kept.exists()
            else "the usage each CrewAI agent reported for its tasks",
            "used_for": [
                "each model job is one agent's task: pick offers, word the manager's cards, and read a confirmation"
                + ("" if any("Acknowledgement" in a for a in by) else " (no confirmation needed one in this run)"),
                "a task that finished is kept by the workflow; a cut-off one is done again, once",
            ],
            "holds": [[f"{a}: tasks", n] for a, n in sorted(by.items(), key=lambda kv: AGENT_ORDER.get(kv[0], 9))]
            + [[f"{a}: tokens", tok[a]] for a in sorted(by, key=lambda a: AGENT_ORDER.get(a, 9))],
        }
    )

    # Nasiko: the trace and the model router, as Nasiko itself recorded them
    nas = saved(run, "nasiko.json") or {}
    main = (nas.get("runs") or {}).get(inst) or {}
    rec = main.get("nasiko_recorded") or {}
    router = (rec.get("router") or {}).get("all") or {}
    spans = sum((v.get("spans") or 0) for v in (nas.get("runs") or {}).values())
    out.append(
        {
            "id": "nasiko",
            "name": "Nasiko",
            "source": "read from Nasiko's API: its trace store and its LLM router's records",
            "used_for": [
                "keeps every step as a span, one trace across the crash",
                "routes every model call (LLM router) and prices it",
                "serves the agents' memory reads (MCP gateway)",
                "is the witness the replay check compares the trace with",
            ],
            "holds": [
                ["spans kept (all instances)", spans or None],
                ["traces", len(nas.get("runs") or {}) or None],
                ["model calls through the router", router.get("calls")],
                [
                    "tokens in / out",
                    f"{router.get('input_tokens')} / {router.get('output_tokens')}" if router else None,
                ],
                ["model cost (USD)", router.get("cost_usd")],
                ["memory reads through the MCP gateway", (rec.get("gateway_requests") or {}).get("all")],
                [
                    "models",
                    ", ".join(m.split("/")[-1] for m in (router and (rec.get("router") or {}).get("models") or [])),
                ],
            ],
        }
    )
    for a in out:
        a["holds"] = [h for h in a["holds"] if h[1] not in (None, "", "None / None")]
    return out
