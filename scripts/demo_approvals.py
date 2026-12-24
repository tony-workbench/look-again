"""The demo's approvals screen: who was asked what, and who answered (part of scripts/build_demo.py)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lookagain import config  # noqa: E402
from scripts.demo_records import ask_card, load_trace, needed, saved  # noqa: E402

ASKED = {
    "po_approval": "The whole order",
    "director_approval": "Second signature: the whole order",
    "decision": "A changed line",
    "director_line": "Second signature: one line",
    "replan": "A late part",
}
NOBODY = "break-13"  # the recorded break run where nobody answered: a reminder, then the deputy
BRAKE = "break-09"  # the recorded break run where a breaker pressed Stop, then the worker was killed
PRICED = "break-12"  # the recorded break run where the supplier confirmed line 150 above its approved price


def brakes() -> dict:
    """The five breakers with their limits (lookagain/safety.py), and the one that tripped in BRAKE:
    what happened, in seconds from that run's start."""
    from lookagain import safety

    r = needed(BRAKE, "result.json")
    t0 = r["events"][0]["ts"]
    why = next(
        (x.get("why") for x in load_trace(BRAKE) if x["kind"] == "safety" and x.get("name") == "held" and x.get("why")),
        None,
    )
    said = {
        "stop_pressed": "Stop pressed by the breaker",
        "crash": "computer goes down",
        "restart": "comes back",
        "resumed": "a person presses Resume",
        "finished": "order finished",
    }
    stop_at = next(e["ts"] for e in r["events"] if e["what"] == "stop_pressed")
    steps = [
        {
            "s": round(e["ts"] - t0, 1),
            "what": said[e["what"]] + (" (still stopped)" if e["what"] == "restart" and e["ts"] > stop_at else ""),
            "kind": e["what"],
        }
        for e in r["events"]
        if e["what"] in said and e["ts"] >= stop_at
    ]
    by = next(e["by"] for e in r["events"] if e["what"] == "stop_pressed").split(":", 1)[1]
    line = int(why.split(":")[0].split()[-1]) if why and why.startswith("line ") else None
    return {
        "run": BRAKE,
        "tripped": by,
        "line": line,
        "steps": steps,
        "list": [
            {"id": "spend", "limit": "money ordered passes the money approved"},
            {"id": "outside_approval", "limit": "an order outside its approval"},
            {"id": "order_rate", "limit": f"more than {safety.MAX_ORDERS_PER_MINUTE} orders a minute"},
            {"id": "supplier_errors", "limit": f"{safety.MAX_SUPPLIER_ERRORS} supplier calls in a row fail"},
            {"id": "tokens", "limit": f"over {safety.MAX_TOKENS_PER_RUN:,} model tokens"},
        ],
    }


def price_card() -> dict | None:
    """The card the manager got in PRICED when the supplier confirmed line 150 above its approval."""
    r = needed(PRICED, "result.json")
    m = next((m for m in r["manager"] if m["event"].startswith("ack_review_")), None)
    got = ask_card(m["ask"]) if m else None
    if not m or not got:
        return None
    c = got["card"]
    return {
        "run": PRICED,
        "line": m["lines"][0],
        "title": c["title"],
        "note": c.get("note"),
        "options": [{"id": o["id"], "text": o["text"], "extra_usd": o.get("extra_usd")} for o in c["options_full"]],
        "approved": c.get("approved"),
        "now": c.get("now"),
        "answer": m["answer"],
        "waited_s": round(m["ts"] - m["asked_at"], 1),
    }


def approvals(run: str, why: dict) -> dict:
    """The approvals of the main run, in order, in seconds from its start: who was asked what, who
    answered and how; the approval package; line 131's two scoped approvals; and, from the break run
    where nobody answered, the reminder and the deputy. The waits are the policy's (purchasing.json)."""
    from lookagain import rules

    r, tr = needed(run, "result.json"), load_trace(run)
    t0 = r["events"][0]["ts"]
    crash = next((e["ts"] - t0 for e in r["events"] if e["what"] == "crash"), None)
    pkg = next(x for x in tr if x["kind"] == "step" and x["name"] == "approval_package")
    extra = {x["line"]: x.get("extra_usd") for x in tr if x.get("name") == "save_replan"}
    asks = []
    for m in r["manager"]:
        ln = m["lines"][0] if len(m["lines"]) == 1 else None
        a = m["answer"]
        asks.append(
            {
                "event": m["event"],
                "what": ASKED.get(m["event"], m["event"]),
                "line": ln,
                "lines_n": len(m["lines"]),
                "asked_s": round(m["asked_at"] - t0, 1),
                "waited_s": round(m["ts"] - m["asked_at"], 1),
                "by": a.get("by"),
                "answer": a.get("option") or ("signed" if a.get("approve") else "not signed"),
                **({"extra_usd": extra[ln]} if m["event"] == "director_line" and extra.get(ln) else {}),
            }
        )
    nb = saved(NOBODY, "result.json")
    late = []
    if nb:
        ntr = load_trace(NOBODY)
        for ev in ("po_approval", "director_approval"):
            made = next(x["ts"] for x in ntr if x.get("name") == "ask_create" and x.get("ask") == ev)
            got = next(m for m in nb["manager"] if m["event"] == ev)
            late.append(
                {
                    "what": ASKED[ev],
                    "remind_s": round(
                        next(x["ts"] for x in ntr if x.get("name") == "remind" and x.get("event") == ev) - made, 1
                    ),
                    "deputy_s": round(
                        next(x["ts"] for x in ntr if x.get("name") == "escalate" and x.get("event") == ev) - made, 1
                    ),
                    "answered_s": round(got["ts"] - made, 1),
                    "to": next(x.get("to") for x in ntr if x.get("name") == "escalate" and x.get("event") == ev),
                    "by": got["answer"].get("by"),
                }
            )
    lim = rules.RULESET["limits"]
    return {
        "crash_s": round(crash, 1) if crash else None,
        "asks": asks,
        "package": {k: pkg.get(k) for k in ("lines", "compared_lines", "sole_source_lines", "total_usd")},
        "line131": [
            {k: v for k, v in x.items() if k in ("version", "by", "qty", "unit_price", "decision", "backorder_ok")}
            for x in (why.get("approvals") or [])
        ],
        "nobody": late,
        "scale": r.get("human_scale"),
        "brakes": brakes(),
        "price": price_card(),
        "policy": {
            "remind_h": config.REMIND_AFTER_S / 3600,
            "deputy_h": config.ESCALATE_AFTER_S / 3600,
            "expire_h": config.EXPIRE_AFTER_S / 3600,
            "approval_h": lim["approval_hours"],
            "line_director_usd": config.LINE_DIRECTOR_LIMIT,
        },
    }
