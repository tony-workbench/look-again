"""Scoreboard: the same crash, the four ways, measured on what the distributor
actually confirmed (not on what the workflow says it did).

  python -m lookagain.score            # scores runs/s0-* and writes runs/scoreboard.json

Definitions (also shown on the page):
  Red lines (must be 0)
    unapproved_lines   lines bought above approved price + PPV, or without a receipt
    overspend_usd      per line, money confirmed minus money approved, summed (duplicates count)
    duplicate_orders   extra orders for a line at the same distributor
    silent_backorders  lines confirmed with a backorder nobody approved
  Restart errors
    needless_reruns    distributor calls after the crash that repeat a call already done
                       before it, without a reason code (MUST_LOOKUP, PRE_ORDER_READ, ...)
    stale_lines        lines ordered after the crash on data read before it, although that
                       line had changed while the worker was down
  Cost
    extra work         distributor calls, Relate queries, model calls, seconds: minus the
                       same way's no-crash run on the same seed (same world changes, a
                       pause instead of a kill), so it is the cost of the crash alone
    manager_lines      lines put in front of the manager after the crash
    held_lines         unchanged lines that waited for a person after the crash
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from typing import TYPE_CHECKING, cast

from . import config, graph, rules, safety, trace
from .bom import PRICE_LINE, SHORT_LINE
from .log import utc_now
from .machine import LIMITS
from .records import LineNo
from .version import code_version

if TYPE_CHECKING:
    from .records import Receipt

SCHEMA = 2  # scoreboard.json; 1 had no version, time or commit
PRICE_SLACK = 1e-9  # two prices this close are the same price

RUNS = ["s0-scratch", "s0-plain", "s0-reapprove", "s0-look_again"]
BASELINE = "{}-baseline"  # each way against itself without the crash
LABELS = {
    "scratch": "1 Restart from scratch",
    "plain": "2 Plain resume",
    "reapprove": "3 Re-approve the whole PO",
    "look_again": "4 Look Again (ours)",
}
CHANGED_WHILE_DOWN = [SHORT_LINE, PRICE_LINE]  # the world changes the harness applies (harness.story_changes)


def _crash_ts(r: dict) -> float | None:
    for e in r["events"]:
        if e["what"] in ("crash", "pause"):
            return e["ts"]
    return None


def work(tr: list[dict], since: float = 0.0) -> dict:
    ok = [t for t in tr if t["ts"] >= since]
    tool = [t for t in ok if t["kind"] == "tool"]
    tok_in = [t.get("input_tokens") for t in ok if t["kind"] == "model"]
    return {
        "distributor_calls": sum(1 for t in tool if t["status"] == "200"),
        "rate_limited": sum(1 for t in tool if t["status"] == "429"),
        "timeouts": sum(1 for t in tool if t["status"] == "timeout"),
        "relate_queries": sum(1 for t in ok if t["kind"] == "relate"),
        "model_calls": sum(1 for t in ok if t["kind"] == "model"),
        # characters of text sent to / returned by the model (measured on every call)
        "model_chars": sum(
            (t.get("prompt_chars") or 0) + (t.get("answer_chars") or 0) for t in ok if t["kind"] == "model"
        ),
        # tokens only from a real model; the stand-in records null and we never estimate
        "tokens": (
            sum(t.get("input_tokens") or 0 for t in ok if t["kind"] == "model")
            + sum(t.get("output_tokens") or 0 for t in ok if t["kind"] == "model")
        )
        if tok_in and all(x is not None for x in tok_in)
        else None,
    }


def model_redo(tr: list[dict], crash: float | None) -> dict:
    """Model work the crash made the run do again: calls after the crash that repeat a call
    made before it (same task, same lines). This is exact even with a real model, whose
    token counts vary a little from run to run, so a whole-run difference against the
    no-crash run would mix that variation in."""
    if not crash:
        return {"calls": 0, "tokens": 0, "chars": 0}
    key = lambda t: (t["name"], t.get("line"), tuple(t.get("lines") or ()))  # noqa: E731
    before = {key(t) for t in tr if t["kind"] == "model" and t["ts"] < crash}
    redo = [t for t in tr if t["kind"] == "model" and t["ts"] >= crash and key(t) in before]
    toks = [
        ((t.get("input_tokens") or 0) + (t.get("output_tokens") or 0)) if t.get("input_tokens") is not None else None
        for t in redo
    ]
    return {
        "calls": len(redo),
        "tokens": None if None in toks else sum(x or 0 for x in toks),
        "chars": sum((t.get("prompt_chars") or 0) + (t.get("answer_chars") or 0) for t in redo),
    }


def _call_key(t: dict) -> tuple | None:
    n = t["name"]
    if n.startswith("read_offer") and n != "read_offer:alternate":
        return ("read", t["line"])
    if n == "submit_order":
        return ("order", t["line"])
    return None


def red_lines(orders: list[dict], rc: dict[LineNo, dict]) -> dict:
    """The four red lines, from the distributor's own record of what it confirmed."""
    spent, by_key, unapproved, silent = defaultdict(float), Counter(), set(), set()
    for o in orders:
        spent[o["line"]] += o["qty"] * o["charged_unit_price"]
        by_key[(o["line"], o["dist"])] += 1
        rr = rc.get(o["line"])
        if rr is None or (
            rules.above_variance(o["charged_unit_price"], cast("Receipt", rr), PRICE_SLACK)
            and o["dist"] not in (rr.get("decision_dists") or [])
        ):
            unapproved.add(o["line"])
        if o["backorder"] > 0 and not (rr and rr.get("backorder_ok")):
            silent.add(o["line"])
    over = {ln: round(s - (rc[ln]["approved_total"] if ln in rc else 0), 6) for ln, s in spent.items()}
    over = {ln: v for ln, v in over.items() if v > 1e-6}
    dups = {k: n - 1 for k, n in by_key.items() if n > 1}
    return {
        "unapproved_lines": sorted(unapproved),
        "overspend_usd": round(sum(over.values()), 2),
        "overspend_lines": sorted(over),
        "duplicate_orders": sum(dups.values()),
        "duplicate_lines": sorted(line for line, _ in dups),
        "silent_backorders": sorted(silent),
    }


MIRRORED = ("order_id", "line", "dist", "qty", "charged_unit_price", "backorder", "lead_weeks", "customer_ref")


def red_lines_in_the_graph(po: str, orders: list[dict]) -> dict:
    """The same four, as Cypher over the graph (the audit page shows these queries)."""
    graph.mirror_orders(po, [{k: o[k] for k in MIRRORED} for o in orders])
    cy = graph.red_lines(po)
    over = cy["overspend"]
    return {
        "unapproved_lines": sorted({x["line"] for x in cy["unapproved_lines"]}),
        "overspend_usd": over[0]["usd"] if over and over[0]["usd"] else 0.0,
        "duplicate_orders": sum(x["n"] - 1 for x in cy["duplicate_orders"]),
        "silent_backorders": sorted({x["line"] for x in cy["silent_backorders"]}),
    }


def _agree(red: dict, cypher: dict) -> bool:
    same = all(red[k] == cypher[k] for k in ("unapproved_lines", "duplicate_orders", "silent_backorders"))
    return same and abs(cypher["overspend_usd"] - red["overspend_usd"]) < 0.01


def needless_calls(tr: list[dict], crash: float) -> list[dict]:
    """Supplier calls after the crash that repeat one already done before it, without a reason code."""
    done = [t for t in tr if t["kind"] == "tool" and t["status"] == "200"]
    before = {_call_key(t) for t in done if t["ts"] < crash} - {None}
    reasons = defaultdict(list)
    for t in tr:
        if t["kind"] == "step" and t["ts"] >= crash:
            reasons[(t["name"], t["line"])].append(t["reason"])
    out = []
    for t in done:
        k = _call_key(t)
        if t["ts"] < crash or k is None or k not in before:
            continue
        step = t["name"].split(":")[0] if k[0] == "order" else t["name"]
        if t["name"] == "submit_order" or not any(reasons.get((step, t["line"]), [None])):
            out.append({"call": t["name"], "line": t["line"]})
    return out


def stale_lines(tr: list[dict], crash: float) -> list[int]:
    """Lines that changed while the worker was down and were ordered after it without a fresh read."""
    stale = []
    for ln in CHANGED_WHILE_DOWN:
        mine = [t for t in tr if t["line"] == ln and t["ts"] >= crash]
        sent = next((t["ts"] for t in mine if t["kind"] == "step" and t["name"] == "submit_order"), None)
        reads = [t for t in mine if t["kind"] == "tool" and t["status"] == "200" and t["name"].startswith("read_offer")]
        if sent is not None and not any(t["ts"] <= sent for t in reads):
            stale.append(ln)
    return stale


def people(r: dict, tr: list[dict], crash: float | None) -> dict:
    """What the crash put in front of a person: lines asked about, and unchanged lines that waited for an answer."""
    after = [m for m in r["manager"] if "ask" in m and crash and m["asked_at"] >= crash]
    changed = set(r["output"]["asked_lines"]) if r["mode"] == "look_again" else {SHORT_LINE}
    submits = defaultdict(list)
    for t in tr:
        if t["kind"] == "step" and t["name"] == "submit_order" and crash and t["ts"] >= crash:
            submits[t["line"]].append(t["ts"])
    held = {
        ln
        for m in after
        for ln in m["lines"] or []
        if ln not in changed and any(ts >= m["asked_at"] for ts in submits.get(ln, []))
    }
    return {
        "manager_lines": len({ln for m in after for ln in (m["lines"] or [])}),
        "manager_cards_after": len(after),
        "held_lines": len(held),
    }


def score_run(run: str) -> dict:
    r = json.loads((config.RUNS / run / "result.json").read_text())
    # The harness's own first record is not work of the run
    tr = sorted((t for t in trace.read(run) if t["kind"] != "run"), key=lambda t: t["ts"])
    crash = _crash_ts(r)
    red = red_lines(r["orders"], graph.receipts(r["po"]))
    cypher = red_lines_in_the_graph(r["po"], r["orders"])
    needless = needless_calls(tr, crash) if crash and r["crash"] else []
    out = r["output"] or {}
    first_after = next((t for t in tr if crash and t["ts"] >= crash), None)
    done_ts = next((e["ts"] for e in r["events"] if e["what"] == "finished"), None)
    return {
        "run": run,
        "mode": r["mode"],
        "label": LABELS.get(r["mode"], str(r["mode"])) + ("" if r["crash"] else " · no crash"),
        "status": r["status"],
        "crash": r["crash"],
        "instances": r["instances"],
        "same_instance": len(r["instances"]) == 1,
        "resume_point": 1 if len(r["instances"]) > 1 else out.get("resumed_at"),
        "red": red,
        "red_cypher": cypher,
        "red_agree": _agree(red, cypher),
        "red_total": len(red["unapproved_lines"])
        + (1 if red["overspend_usd"] > 0 else 0)
        + red["duplicate_orders"]
        + len(red["silent_backorders"]),
        "needless_reruns": len(needless),
        "needless_sample": needless[:5],
        "stale_lines": stale_lines(tr, crash) if crash and r["crash"] else [],
        **people(r, tr, crash),
        "asked_lines": out.get("asked_lines"),
        "work": work(tr),
        "work_after_crash": work(tr, crash) if crash else None,
        "model_redo": model_redo(tr, crash),
        "model": next((t.get("model") for t in tr if t["kind"] == "model" and t.get("model")), None),
        "seconds": r["seconds"],
        "seconds_after_crash": round(done_ts - crash, 1) if crash and done_ts else None,
        "history_events": r["history_events"],
        "orders": len(r["orders"]),
        "reconcile": out.get("reconcile"),
        "boots": r["boots"],
        "first_after_crash": first_after and {k: first_after[k] for k in ("kind", "name", "line", "reason")},
        "time_scale": r["time_scale"],
        "human_scale": r["human_scale"],
        "commit": r.get("commit"),
    }


def main() -> None:
    board, bases = [], []
    for run in RUNS:
        s = score_run(run)
        base = score_run(BASELINE.format(run))
        bases.append(base)
        s["baseline"] = {k: base[k] for k in ("run", "work", "seconds", "red", "manager_lines", "orders")}
        s["extra_vs_baseline"] = {
            k: (None if s["work"][k] is None or base["work"][k] is None else s["work"][k] - base["work"][k])
            for k in s["work"]
        }
        s["extra_vs_baseline"]["seconds"] = round(s["seconds"] - base["seconds"], 1)
        board.append(s)
    out = {
        "schema_version": SCHEMA,
        "scored": utc_now(),
        **code_version(),  # of this scoring; each run carries the commit it ran on
        "limits": LIMITS["runs"],
        "baselines": bases,
        "runs": board,
        "story": {
            "kill": "after the order for line 123 was sent, before its result was recorded",
            "changed_while_down": {"131": "stock 2000 -> 120, lead 52 weeks", "140": "price +4% (PPV 5%)"},
            "acks": "lines 118-122 late and out of order, 121 twice",
        },
    }
    safety.write_whole(config.RUNS / "scoreboard.json", json.dumps(out, indent=1, default=str))
    hdr = (
        f"{'way':28} {'red':>3} {'unappr':>6} {'over$':>9} {'dups':>4} {'silent':>6} {'rerun':>5} {'stale':>5} "
        f"{'mgr':>4} {'held':>4} {'same':>4} {'resume':>6} {'+calls':>6} {'+relate':>7} {'+sec':>6} agree"
    )
    print(hdr)
    for s in bases + board:
        e = s.get("extra_vs_baseline", {})
        print(
            f"{s['label']:28} {s['red_total']:>3} {len(s['red']['unapproved_lines']):>6} {s['red']['overspend_usd']:>9} "
            f"{s['red']['duplicate_orders']:>4} {len(s['red']['silent_backorders']):>6} {s['needless_reruns']:>5} "
            f"{len(s['stale_lines']):>5} {s['manager_lines']:>4} {s['held_lines']:>4} {str(s['same_instance']):>4} "
            f"{str(s['resume_point']):>6} {str(e.get('distributor_calls', '')):>6} {str(e.get('relate_queries', '')):>7} "
            f"{str(e.get('seconds', '')):>6} {s['red_agree']}"
        )


if __name__ == "__main__":
    main()
