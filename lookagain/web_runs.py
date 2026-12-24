"""The recorded runs, read-only: the scoreboard, the trace before and after the crash, the 3D bike's
parts, the repairs, the brief, the audit queries and the why of one line. Everything comes from
runs/*.json, the trace files and Relate."""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Literal

import httpx
from fastapi import APIRouter
from neo4j.exceptions import CypherSyntaxError

from . import config, graph, trace, web_state
from .bom import BOM, BY_LINE, PRICE_LINE, SHORT_LINE
from .log import error_code, log
from .records import LineNo
from .schemas import ApiError

router = APIRouter()


@router.get("/api/scoreboard")
def scoreboard() -> dict:
    return web_state.scoreboard()


@router.get("/api/runs")
def runs() -> list[dict]:
    out = []
    for d in sorted(config.RUNS.iterdir()):
        try:
            r = web_state.result(d.name)
        except ApiError:  # no result yet, or not a whole run
            continue
        out.append({k: r[k] for k in ("run", "mode", "crash", "status", "seconds")})
    return out


SPAN_FIELDS = ("kind", "name", "line", "reason", "status", "boot", "ms", "from_boot")


def _crash_at(r: dict) -> float | None:
    """When the worker was killed, or when the baseline paused at the same point."""
    return next((e["ts"] for e in r["events"] if e["what"] in ("crash", "pause")), None)


def _fates(spans: list[dict], ct: float) -> dict[int, str]:
    """What became of each line after the restart, told from its own spans."""
    before = {s["line"] for s in spans if s["t"] < ct and s["kind"] == "step" and s["name"] == "submit_order"}
    after = defaultdict(list)
    for s in spans:
        if s["t"] >= ct:
            after[s["line"]].append(s)
    fate = {}
    for ln in sorted(BY_LINE):
        reasons = {s["reason"] for s in after[ln]}
        sent = next((s for s in after[ln] if s["kind"] == "step" and s["name"] == "submit_order"), None)
        if "MUST_LOOKUP" in reasons:
            fate[ln] = "lookup"
        elif "CHANGED_LINE" in reasons:
            fate[ln] = "asked"
        elif sent and ln in before:
            fate[ln] = "resent"
        elif sent:
            read = any(
                s["kind"] == "tool" and s["name"].startswith("read_offer") and s["status"] == "200"
                for s in after[ln]
                if s["t"] <= sent["t"]
            )
            fate[ln] = "fresh" if read else "stale"
        elif ln in before:
            fate[ln] = "kept"
    return fate


@router.get("/api/trace/{run}")
def trace_view(run: str) -> dict:
    """Before/after view: every span, tagged by worker boot, plus per-line rows."""
    r = web_state.result(run)
    tr = sorted(trace.read(run), key=lambda t: t["ts"])
    crash, t0 = _crash_at(r), tr[0]["ts"] if tr else 0
    spans = [{**{k: t.get(k) for k in SPAN_FIELDS}, "t": round(t["ts"] - t0, 3), "instance": t["instance"]} for t in tr]
    ct = (crash - t0) if crash else None
    before = [s for s in spans if ct is None or s["t"] < ct]
    after = [s for s in spans if ct is not None and s["t"] >= ct]
    per_line = defaultdict(lambda: {"before": [], "after": []})
    for key, part in (("before", before), ("after", after)):
        for s in part:
            if s["line"] is not None:
                per_line[s["line"]][key].append(s)
    return {
        "run": run,
        "mode": r["mode"],
        "crash_t": ct,
        "fate": {} if ct is None else _fates(spans, ct),
        "events": [{**e, "t": round(e["ts"] - t0, 3)} for e in r["events"]],
        "boots": r["boots"],
        "instances": r["instances"],
        "before": Counter(s["kind"] for s in before),
        "after": Counter(s["kind"] for s in after),
        "reasons_after": Counter(s["reason"] for s in after if s["reason"]),
        "spans": spans,
        "lines": {str(k): v for k, v in sorted(per_line.items())},
    }


def _line_states(r: dict) -> dict[int, dict]:
    """State of every line for the 3D bike, from the distributor's record and the run."""
    orders = defaultdict(list)
    for o in r["orders"]:
        orders[o["line"]].append(o)
    out = r.get("output") or {}
    asked = set(out.get("asked_lines") or [])
    res = out.get("results") or {}
    tr = trace.read(r["run"])
    crash = _crash_at(r)
    kept = {t["line"] for t in tr if t["kind"] == "kept" and t["name"] == "place_order"}
    repaired = {t["line"] for t in tr if t["kind"] == "repair" and t["line"]}
    states = {}
    for b in BOM:
        n = b.line
        os_ = orders.get(n, [])
        dup = Counter(o["dist"] for o in os_)
        cls = (res.get(str(n)) or {}).get("cls")
        if any(v > 1 for v in dup.values()):
            st = "duplicate"
        elif any(o["backorder"] > 0 for o in os_) and n not in asked:
            st = "silent_backorder"
        elif n in asked and r["mode"] != "reapprove":
            st = "asked"
        elif n in repaired:
            st = "repaired"
        elif cls == "within_ppv":
            st = "noted"
        elif not os_:
            st = "not_ordered"
        elif crash and n in kept:
            st = "kept"
        else:
            st = "ordered"
        states[n] = {
            "state": st,
            "orders": [
                {k: o[k] for k in ("dist", "qty", "charged_unit_price", "backorder", "lead_weeks", "order_id")}
                for o in os_
            ],
        }
    return states


@router.get("/api/board/{run}")
def board(run: str) -> dict:
    r = web_state.result(run)
    states = _line_states(r)
    parts = []
    for b in BOM:
        for ref, (x, y, z) in zip(b.designators, b.xy):
            parts.append({"ref": ref, "x": x, "y": y, "z": z, "line": b.line})
    lines = [
        {
            "line": b.line,
            "mpn": b.mpn,
            "manufacturer": b.manufacturer,
            "kind": b.kind,
            "package": b.package,
            "name": b.name,
            "alt": b.alt,
            "designators": b.designators,
            "qty": b.qty,
            "approved_price": b.approved_price,
            "ppv": b.ppv,
            "description": b.description,
            **states[b.line],
        }
        for b in BOM
    ]
    return {"run": run, "mode": r["mode"], "crash": r["crash"], "parts": parts, "lines": lines}


@router.get("/api/asks/history/{run}")
def asks_history(run: str) -> list[dict]:
    r = web_state.result(run)
    return r["manager"]


REPAIR_FIELDS = "kind name line reason duplicates out_of_order acks tool_calls tokens attempt".split()


@router.get("/api/repairs/{run}")
def repairs(run: str) -> dict:
    r = web_state.result(run)
    tr = trace.read(run)
    out = r.get("output") or {}
    rows = [{k: t.get(k) for k in REPAIR_FIELDS} for t in tr if t["kind"] == "repair" or t["reason"] == "MUST_LOOKUP"]
    noted = [int(k) for k, v in (out.get("results") or {}).items() if v.get("cls") == "within_ppv"]
    return {"run": run, "repairs": rows, "reconcile": out.get("reconcile"), "noted_within_ppv": noted}


def _crossed(red: dict) -> str:
    bits = []
    if red["duplicate_orders"]:
        bits.append(f"{red['duplicate_orders']} duplicate orders")
    if red["overspend_usd"]:
        bits.append(f"USD {red['overspend_usd']:.2f} spent without approval")
    if red["silent_backorders"]:
        lines = ", ".join(map(str, red["silent_backorders"]))
        bits.append(f"line {lines} ordered into a backorder nobody approved")
    if red["unapproved_lines"]:
        bits.append(f"{len(red['unapproved_lines'])} lines bought above the approved price")
    return "Red lines crossed: " + "; ".join(bits) + "."


def _two_lines(r: dict) -> str:
    """The line that ran short and the line whose price rose, in a Look Again run."""
    split = {o["dist"]: o["qty"] for o in r["orders"] if o["line"] == SHORT_LINE}
    chosen = " + ".join(
        f"{q} from the {'second approved supplier' if d == 'alt' else 'primary supplier'}"
        for d, q in sorted(split.items(), key=lambda x: x[0] != "dk")
    )
    return (
        f"Line {SHORT_LINE} ({BY_LINE[SHORT_LINE].name.lower()}) ran short while the worker was down; only that line "
        f"was asked, and the manager chose {chosen}. Line {PRICE_LINE} ({BY_LINE[PRICE_LINE].name.lower()}) rose 4%, "
        "inside the approved 5%, so it was ordered and noted."
    )


@router.get("/api/brief/{run}")
def brief(run: str) -> dict:
    """The run brief, written from the numbers (no model needed)."""
    s = next((x for x in web_state.scoreboard()["runs"] if x["run"] == run), None)
    if s is None:
        raise ApiError(404, "NOT_ON_SCOREBOARD", "not on the scoreboard")
    r, e = web_state.result(run), s["extra_vs_baseline"]
    en = [
        f"{s['label']}: the worker was killed after the order for line 123 was sent and before it was recorded.",
        f"The same Dapr instance ({s['instances'][0]}) picked up at line {s['resume_point']}."
        if s["same_instance"]
        else "A new run started from line 1.",
        "Red lines: none. No order without approval, no unapproved spend, no duplicate, no silent backorder."
        if s["red_total"] == 0
        else _crossed(s["red"]),
        f"Lines put in front of the manager after the crash: {s['manager_lines']}; "
        f"unchanged lines held waiting: {s['held_lines']}.",
        f"Cost of the crash against the same way without it: {e['distributor_calls']:+d} supplier calls, "
        f"{e['relate_queries']:+d} Relate queries, {e['model_calls']:+d} model calls "
        f"({e['model_chars']:+,d} characters of model text), {e['seconds']:+.1f} s.",
    ]
    if s["mode"] == "look_again":
        en.append(_two_lines(r))
    measured = s["work"]["tokens"] is not None
    en.append(f"Token counts: {'measured' if measured else 'not shown (no real model was configured for this run)'}.")
    return {"run": run, "en": en, "time_scale": r["time_scale"], "human_scale": r["human_scale"]}


@router.get("/api/audit/{run}")
def audit(run: str) -> dict:
    r = web_state.result(run)
    po, crash = r["po"], next((e["ts"] for e in r["events"] if e["what"] == "crash"), None)
    with web_state.relate():
        opened, receipts = len(graph.quantities(po)), len(graph.receipts(po))
        moved = graph.changes_since(po, crash) if crash else "this run had no crash"
        red = [
            {"name": k, "cypher": q.strip(), "result": graph.run(q, po=po)} for k, q in graph.RED_LINE_QUERIES.items()
        ]
    qs = [
        ("quantities (opening the PO)", graph.Q_QUANTITIES, {"rows": opened}),
        ("newest receipt per line (first read after a restart)", graph.Q_RECEIPTS, {"rows": receipts}),
        ("order record for a line (before every order)", graph.Q_ORDER_GET, {}),
        ("complete a half-written record (MERGE, never a second node)", graph.Q_ORDER_COMPLETE, {}),
        ("alternate authorized sources (ask card)", graph.Q_ALTERNATES, {}),
        ("offers that moved after the crash (SUPERSEDES chain)", graph.Q_CHANGES_SINCE, {"result": moved}),
        ("why one line was handled as it was (multi-hop walk, also read over MCP)", graph.Q_WHY, {}),
        ("find a part by words (full-text index)", graph.Q_SEARCH_PARTS, {}),
    ]
    queries = [{"name": name, "cypher": q.strip(), **extra} for name, q, extra in qs]
    return {"run": run, "po": po, "queries": queries, "red_lines": red}


@router.get("/api/why/{run}/{line}")
def why(run: str, line: int, via: Literal["bolt", "mcp"] = "bolt") -> dict:
    """Why a line was handled as it was. via=mcp reads through Relate's read-only MCP server."""
    po = web_state.result(run)["po"]
    if via == "mcp":
        from .memory import Memory

        try:
            return {"via": "mcp", "why": Memory().why(po, line)}
        except (httpx.HTTPError, RuntimeError, OSError) as e:  # PermissionError (more than reading) is an OSError
            log("relate_mcp_failed", "error", code=error_code(e))
            raise ApiError(
                503, "RELATE_OFFLINE", "Relate's read-only server is not answering. Start it with scripts/stack.sh up."
            ) from e
    with web_state.relate():
        return {"via": "bolt", "why": graph.why(po, LineNo(line))}


@router.get("/api/search/{run}")
def search(run: str, q: str) -> dict:
    po = web_state.result(run)["po"]
    with web_state.relate():
        try:
            return {"query": q, "parts": graph.search_parts(po, q)}
        except CypherSyntaxError as e:  # a query the full-text syntax cannot parse
            raise ApiError(400, "BAD_SEARCH", "Could not search for that; try plain words.") from e
