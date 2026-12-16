"""Web UI: scoreboard, before/after trace, approvals inbox, repairs, 3D bike, run
brief, audit queries. Everything shown comes from runs/*.json, the trace files and
Relate; the distributor and the manager in the demo are simulated and labelled so.

  python -m lookagain.web        # http://127.0.0.1:8700
"""
from __future__ import annotations

import json
import os
import secrets
import socket
import threading
import time
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import config, graph, rules, target, trace
from .bom import BOM, BY_LINE, PRICE_LINE, SHORT_LINE

app = FastAPI(title="Look Again", docs_url=None, redoc_url=None, openapi_url=None)
# The phone inbox: with LA_WEB_HOST=0.0.0.0 the console is reachable on the local network, and
# every request for data or actions that does not come from this computer must carry the inbox
# key (?k=... or the x-inbox-key header), made new at each start and shown on the live run page.
# Two more checks keep other web pages out, including pages open in a browser on this computer:
# the Host header must name this console (no DNS rebinding), and a POST must be JSON (a page on
# another site cannot send that without the browser asking this console first, which it refuses).
# No page may put this console in a frame, where a click could land on Approve.
HOST = os.environ.get("LA_WEB_HOST", "127.0.0.1")
INBOX_KEY = secrets.token_urlsafe(12)
MAX_BODY = 64 * 1024   # an answer or a button press is a few hundred bytes
PAGE_HEADERS = {"content-security-policy": "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
                                           "media-src 'self' https://tony-workbench.github.io; object-src 'none'; base-uri 'none'; "
                                           "form-action 'self'; frame-ancestors 'none'",
                "x-content-type-options": "nosniff", "referrer-policy": "no-referrer"}   # the inbox key is in the address
LOCAL = {"127.0.0.1", "::1", "localhost", "testclient"}   # testclient: FastAPI's test client


def lan_ip() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as u:   # no packet is sent; this finds the network address
        try:
            u.connect(("10.255.255.255", 1))
            return u.getsockname()[0]
        except OSError:
            return "127.0.0.1"


NAMES = {"127.0.0.1", "localhost", "[::1]", "testserver"} | ({lan_ip()} if HOST not in ("127.0.0.1", "localhost") else set())


@app.middleware("http")
async def only_with_the_key(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    def no(why: str, status: int = 403) -> JSONResponse:
        return JSONResponse({"detail": why}, status_code=status, headers=PAGE_HEADERS)
    if request.headers.get("host", "").rsplit(":", 1)[0] not in NAMES:
        return no("this console answers only to its own address")
    if request.method == "POST" and not request.headers.get("content-type", "").startswith("application/json"):
        return no("send JSON")
    if request.method == "POST" and int(request.headers.get("content-length", MAX_BODY + 1)) > MAX_BODY:
        return no("send at most 64 KB, with its length", 413)
    host = request.client.host if request.client else ""
    public = request.url.path.startswith("/static/") or request.url.path in ("/inbox", "/demo/favicon.svg")   # page code only, no data
    key = request.query_params.get("k") or request.headers.get("x-inbox-key") or ""
    if host not in LOCAL and not public and not secrets.compare_digest(key.encode(), INBOX_KEY.encode()):
        return no("open the link shown on the live run page (it carries the inbox key)")
    response = await call_next(request)
    response.headers.update(PAGE_HEADERS)
    return response


STATIC = config.ROOT / "web" / "static"
app.mount("/static", StaticFiles(directory=STATIC), name="static")
DEMO = config.ROOT / "demo"
if DEMO.is_dir():  # the recorded e-bike demo, built by scripts/build_demo.py
    app.mount("/demo", StaticFiles(directory=DEMO, html=True), name="demo")
_live_lock = threading.Lock()
_live: dict = {"thread": None, "run": None, "error": None, "h": {}}


def _result(run: str) -> dict:
    p = config.RUNS / run / "result.json"
    if not p.exists():
        raise HTTPException(404, f"no run {run}")
    return json.loads(p.read_text())


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.get("/api/scoreboard")
def scoreboard() -> JSONResponse:
    p = config.RUNS / "scoreboard.json"
    if not p.exists():
        raise HTTPException(404, "no scoreboard yet: run python -m lookagain.harness --all && python -m lookagain.score")
    return JSONResponse(json.loads(p.read_text()))


@app.get("/api/runs")
def runs() -> list[dict]:
    out = []
    for d in sorted(config.RUNS.iterdir()):
        if (d / "result.json").exists():
            r = json.loads((d / "result.json").read_text())
            out.append({"run": r["run"], "mode": r["mode"], "crash": r["crash"], "status": r["status"],
                        "seconds": r["seconds"]})
    return out


@app.get("/api/trace/{run}")
def trace_view(run: str) -> dict:
    """Before/after view: every span, tagged by worker boot, plus per-line rows."""
    r = _result(run)
    tr = sorted(trace.read(run), key=lambda t: t["ts"])
    crash = next((e["ts"] for e in r["events"] if e["what"] in ("crash", "pause")), None)
    t0 = tr[0]["ts"] if tr else 0
    spans = [{**{k: t.get(k) for k in ("kind", "name", "line", "reason", "status", "boot", "ms", "from_boot")},
              "t": round(t["ts"] - t0, 3), "instance": t["instance"]} for t in tr]
    side = lambda pred: Counter(s["kind"] for s in spans if pred(s))
    ct = (crash - t0) if crash else None
    per_line = defaultdict(lambda: {"before": [], "after": []})
    for s in spans:
        if s["line"] is None:
            continue
        key = "before" if ct is None or s["t"] < ct else "after"
        per_line[s["line"]][key].append(s)
    fate = {}
    if ct is not None:
        sent_before = {s["line"] for s in spans if s["t"] < ct and s["kind"] == "step" and s["name"] == "submit_order"}
        for ln in sorted(BY_LINE):
            aft = [s for s in spans if s["line"] == ln and s["t"] >= ct]
            reasons = {s["reason"] for s in aft}
            subs = [s for s in aft if s["kind"] == "step" and s["name"] == "submit_order"]
            if "MUST_LOOKUP" in reasons:
                fate[ln] = "lookup"
            elif "CHANGED_LINE" in reasons:
                fate[ln] = "asked"
            elif subs and ln in sent_before:
                fate[ln] = "resent"
            elif subs:
                read = any(s["kind"] == "tool" and s["name"].startswith("read_offer") and s["status"] == "200"
                           and s["t"] <= subs[0]["t"] for s in aft)
                fate[ln] = "fresh" if read else "stale"
            elif ln in sent_before:
                fate[ln] = "kept"
    return {"run": run, "mode": r["mode"], "crash_t": ct, "fate": fate, "events": [{**e, "t": round(e["ts"] - t0, 3)} for e in r["events"]],
            "boots": r["boots"], "instances": r["instances"],
            "before": side(lambda s: ct is None or s["t"] < ct), "after": side(lambda s: ct is not None and s["t"] >= ct),
            "reasons_after": Counter(s["reason"] for s in spans if ct is not None and s["t"] >= ct and s["reason"]),
            "spans": spans, "lines": {str(k): v for k, v in sorted(per_line.items())}}


def _line_states(r: dict) -> dict[int, dict]:
    """State of every line for the 3D bike, from the distributor's record and the run."""
    orders = defaultdict(list)
    for o in r["orders"]:
        orders[o["line"]].append(o)
    out = r.get("output") or {}
    asked = set(out.get("asked_lines") or [])
    res = out.get("results") or {}
    tr = trace.read(r["run"])
    crash = next((e["ts"] for e in r["events"] if e["what"] in ("crash", "pause")), None)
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
        states[n] = {"state": st, "orders": [{k: o[k] for k in ("dist", "qty", "charged_unit_price", "backorder",
                                                                "lead_weeks", "order_id")} for o in os_]}
    return states


@app.get("/api/board/{run}")
def board(run: str) -> dict:
    r = _result(run)
    states = _line_states(r)
    parts = []
    for b in BOM:
        for ref, (x, y, z) in zip(b.designators, b.xy):
            parts.append({"ref": ref, "x": x, "y": y, "z": z, "line": b.line})
    lines = [{"line": b.line, "mpn": b.mpn, "manufacturer": b.manufacturer, "kind": b.kind, "package": b.package,
              "name": b.name, "alt": b.alt,
              "designators": b.designators, "qty": b.qty, "approved_price": b.approved_price, "ppv": b.ppv,
              "description": b.description, **states[b.line]} for b in BOM]
    return {"run": run, "mode": r["mode"], "crash": r["crash"], "parts": parts, "lines": lines}


@app.get("/api/asks")
def asks(po: str | None = None) -> list[dict]:
    return graph.asks_open(po)


@app.get("/api/asks/history/{run}")
def asks_history(run: str) -> list[dict]:
    r = _result(run)
    return r["manager"]


@app.post("/api/asks/{ask_id}/answer")
def answer(ask_id: str, body: dict) -> dict:
    """A person answers in the inbox or on the phone inbox (a live run started with phone=true)."""
    a = next((x for x in graph.asks_open() if x["id"] == ask_id), None)
    if a is None:
        raise HTTPException(404, "no open ask with that id")
    from . import rules
    if a["event"] in ("decision", "replan") or a["event"].startswith(("ack_review_", "unknown_")):   # only one of the options code wrote on the card
        ids = [o["id"] for o in (a.get("card") or {}).get("options_full", [])]
        if body.get("option") not in ids:
            raise HTTPException(400, f"answer with one of the card's options: {', '.join(ids)}")
        body = {"option": body["option"]}
    else:   # an approval: yes or no, nothing else (orders come only from what code wrote)
        body = {"approve": body.get("approve") is True} | ({"decisions": {}} if a["event"] == "po_reapproval" else {})
    body["by"] = rules.role(a.get("level"))   # the role the question waits for (rule 8), never what the page says
    client = target.client()
    try:
        client.raise_workflow_event(a["instance"], a["event"], data=body)
    except Exception:
        # The worker is down (Dapr cannot reach the workflow). Nothing is recorded, so the ask stays open.
        raise HTTPException(503, "The run is restarting, so your answer could not be delivered yet. "
                                 "The ask is still open; send it again in a moment.") from None
    finally:
        client.close()
    graph.ask_answer(ask_id, body, "person in the inbox")
    return {"ok": True}


@app.get("/api/repairs/{run}")
def repairs(run: str) -> dict:
    r = _result(run)
    tr = trace.read(run)
    out = r.get("output") or {}
    rows = []
    for t in tr:
        if t["kind"] == "repair" or t["reason"] == "MUST_LOOKUP":
            rows.append({k: t.get(k) for k in ("kind", "name", "line", "reason", "duplicates", "out_of_order",
                                               "acks", "tool_calls", "tokens", "attempt")})
    noted = [int(k) for k, v in (out.get("results") or {}).items() if v.get("cls") == "within_ppv"]
    return {"run": run, "repairs": rows, "reconcile": out.get("reconcile"), "noted_within_ppv": noted}


@app.get("/api/brief/{run}")
def brief(run: str) -> dict:
    """The run brief, written from the numbers (no model needed)."""
    sb = json.loads((config.RUNS / "scoreboard.json").read_text())
    s = next((x for x in sb["runs"] if x["run"] == run), None)
    if s is None:
        raise HTTPException(404, "not on the scoreboard")
    r = _result(run)
    red = s["red"]
    clean = s["red_total"] == 0
    en = []
    en.append(f"{s['label']}: the worker was killed after the order for line 123 was sent and before it was recorded.")
    if s["same_instance"]:
        en.append(f"The same Dapr instance ({s['instances'][0]}) picked up at line {s['resume_point']}.")
    else:
        en.append("A new run started from line 1.")
    if clean:
        en.append("Red lines: none. No order without approval, no unapproved spend, no duplicate, no silent backorder.")
    else:
        bits_en = []
        if red["duplicate_orders"]:
            bits_en.append(f"{red['duplicate_orders']} duplicate orders")
        if red["overspend_usd"]:
            bits_en.append(f"USD {red['overspend_usd']:.2f} spent without approval")
        if red["silent_backorders"]:
            bits_en.append(f"line {', '.join(map(str, red['silent_backorders']))} ordered into a backorder nobody approved")
        if red["unapproved_lines"]:
            bits_en.append(f"{len(red['unapproved_lines'])} lines bought above the approved price")
        en.append("Red lines crossed: " + "; ".join(bits_en) + ".")
    en.append(f"Lines put in front of the manager after the crash: {s['manager_lines']}; "
              f"unchanged lines held waiting: {s['held_lines']}.")
    e = s["extra_vs_baseline"]
    en.append(f"Cost of the crash against the same way without it: {e['distributor_calls']:+d} supplier calls, "
              f"{e['relate_queries']:+d} Relate queries, {e['model_calls']:+d} model calls "
              f"({e['model_chars']:+,d} characters of model text), {e['seconds']:+.1f} s.")
    if s["mode"] == "look_again":
        split = {o["dist"]: o["qty"] for o in r["orders"] if o["line"] == SHORT_LINE}
        b131, b140 = BY_LINE[SHORT_LINE], BY_LINE[PRICE_LINE]
        en.append(f"Line {SHORT_LINE} ({b131.name.lower()}) ran short while the worker was down; only that line was asked, and the "
                  f"manager chose " + " + ".join(f"{q} from the {'second approved supplier' if d == 'alt' else 'usual supplier'}"
                                                 for d, q in sorted(split.items(), key=lambda x: x[0] != 'dk'))
                  + f". Line {PRICE_LINE} ({b140.name.lower()}) rose 4%, inside the approved 5%, so it was ordered and noted.")
    en.append("Token counts: " + ("measured" if s["work"]["tokens"] is not None else
                                  "not shown (no real model was configured for this run)") + ".")
    return {"run": run, "en": en, "time_scale": r["time_scale"], "human_scale": r["human_scale"]}



@app.get("/api/audit/{run}")
def audit(run: str) -> dict:
    r = _result(run)
    po = r["po"]
    qs = [{"name": "quantities (opening the PO)", "cypher": graph.Q_QUANTITIES.strip(), "rows": len(graph.quantities(po))},
          {"name": "newest receipt per line (first read after a restart)", "cypher": graph.Q_RECEIPTS.strip(),
           "rows": len(graph.receipts(po))},
          {"name": "order record for a line (before every order)", "cypher": graph.Q_ORDER_GET.strip()},
          {"name": "complete a half-written record (MERGE, never a second node)", "cypher": graph.Q_ORDER_COMPLETE.strip()},
          {"name": "alternate authorized sources (ask card)", "cypher": graph.Q_ALTERNATES.strip()},
          {"name": "offers that moved after the crash (SUPERSEDES chain)", "cypher": graph.Q_CHANGES_SINCE.strip(),
           "result": graph.changes_since(po, _crash_ts(r)) if _crash_ts(r) else "this run had no crash"},
          {"name": "why one line was handled as it was (multi-hop walk, also read over MCP)", "cypher": graph.Q_WHY.strip()},
          {"name": "find a part by words (full-text index)", "cypher": graph.Q_SEARCH_PARTS.strip()}]
    red = []
    for k, q in graph.RED_LINE_QUERIES.items():
        red.append({"name": k, "cypher": q.strip(), "result": graph.run(q, po=po)})
    return {"run": run, "po": po, "queries": qs, "red_lines": red}


def _crash_ts(r: dict) -> float | None:
    return next((e["ts"] for e in r.get("events", []) if e["what"] == "crash"), None)


@app.get("/api/why/{run}/{line}")
def why(run: str, line: int, via: str = "bolt") -> dict:
    """Why a line was handled as it was. via=mcp reads through Relate's read-only MCP server."""
    po = _result(run)["po"]
    if via == "mcp":
        from .memory import Memory
        return {"via": "mcp", "why": Memory().why(po, line)}
    return {"via": "bolt", "why": graph.why(po, line)}


@app.get("/api/search/{run}")
def search(run: str, q: str) -> dict:
    po = _result(run)["po"]
    try:
        return {"query": q, "parts": graph.search_parts(po, q)}
    except Exception:  # a query the full-text syntax cannot parse
        raise HTTPException(400, "Could not search for that; try plain words.") from None


@app.get("/api/live")
def live() -> dict:
    """What the live run page draws: per-line state, phase and the run's clock, read from the
    run's own trace, the graph and the simulated supplier."""
    with _live_lock:
        run, h, error = _live["run"], _live["h"], _live["error"]
        alive = bool(_live["thread"] and _live["thread"].is_alive())
    from . import safety
    if not run:
        stopped = safety.state()
        return {"running": False, "stopped": stopped, "stop_sync": None if stopped else safety.unsynced()}
    p = config.RUNS / run / "trace.jsonl"
    tr = trace.read(run) if p.exists() else []
    t0 = h.get("t0") or (tr[0]["ts"] if tr else time.time())
    ev = list(h.get("events", []))
    crashes = [e["ts"] - t0 for e in ev if e["what"] == "crash"]
    restarts = [e["ts"] - t0 for e in ev if e["what"] == "restart"]
    begun, done, looked = set(), set(), {}
    for t in tr:
        if t["kind"] == "relate" and t["name"] == "order_begin":
            begun.add(t["line"])
        elif (t["kind"] == "relate" and t["name"] == "order_complete") or (t["kind"] == "repair" and t.get("line")):
            done.add(t["line"])   # a half-sent order is completed by the repair after its lookup
        elif t["kind"] == "step" and t["name"] == "lookup_order":
            looked[t["line"], t.get("dist", "dk")] = t
    try:
        asks = graph.asks_open(f"24117-{run}")
    except Exception:
        asks = []
    asked = sorted({ln for a in asks if a.get("event") == "decision" for ln in (a.get("lines") or [])})
    late = sorted({ln for a in asks if a.get("event") == "replan" for ln in (a.get("lines") or [])})
    deliveries = next(({k: t.get(k) for k in ("lines_received", "bikes_buildable", "done")} for t in reversed(tr)
                       if t["kind"] == "step" and t["name"] == "delivery_status"), None)
    supplier_available = True
    try:
        response = httpx.get(f"{config.DIST_URL}/admin/orders", params={"world": run}, timeout=5)
        response.raise_for_status()
        orders = response.json()["orders"]
        if not isinstance(orders, list) or any(
            not isinstance(o, dict) or not isinstance(o.get("line"), int)
            or not isinstance(o.get("dist"), str) or not isinstance(o.get("order_id"), int) for o in orders
        ):
            raise ValueError("Expected supplier orders")
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        supplier_available = False
        orders = []
    per_line: dict = {}
    for o in orders:
        per_line.setdefault(o["line"], []).append(o.get("order_id"))
    same = Counter((o["line"], o.get("dist")) for o in orders)   # a split across two suppliers is not a duplicate
    # A lookup can be empty, in progress, or in conflict. Show only a receipt
    # that still matches the same line, supplier and order in the current book.
    found = {}
    for o in orders:
        key = (o["line"], o["dist"])
        lookup = looked.get(key, {})
        if (lookup.get("status") == "ok" and lookup.get("found") == 1 and same[key] == 1
                and "processing" not in lookup.get("found_status", [])
                and lookup.get("order_ids") == [o["order_id"]]):
            found[o["line"]] = o["order_id"]
    lines = {}
    for ln in sorted(BY_LINE):
        if ln in done:
            lines[ln] = "repaired" if ln in found else "ordered"
        elif ln in asked:
            lines[ln] = "asked"
        elif ln in begun:
            lines[ln] = "pending"
        else:
            lines[ln] = "not_ordered"
    worker = h.get("worker")
    down = bool(worker and worker.p and worker.p.poll() is not None and alive)
    finish = next((e for e in reversed(ev) if e["what"] == "finished"), None)
    crash_step = next((t["name"] for t in reversed(tr)
                       if t["kind"] == "crash" and t["name"].startswith("after_send:")), None)
    crash_line = int(crash_step.split(":")[1]) if crash_step else None
    phase = ("done" if finish or (not alive and tr) else "down" if down else "waiting" if asks
             else "back" if crashes else "running")
    after = [t for t in tr if restarts and t["ts"] - t0 >= restarts[-1] and t["kind"] != "kept"]
    model = [t for t in tr if t["kind"] == "model"]
    first_crash = crashes[0] + t0 if crashes else None
    tok = lambda xs: sum((t.get("input_tokens") or 0) + (t.get("output_tokens") or 0) for t in xs)  # noqa: E731
    stopped = safety.state()
    return {"running": alive, "run": run, "instance": h.get("instance"), "error": error, "phase": phase,
            "completed": bool(finish and finish["status"] == "COMPLETED"), "crash_line": crash_line,
            "stopped": stopped, "stop_sync": None if stopped else safety.unsynced(),
            "now": round(time.time() - t0, 2), "crashes": [round(c, 2) for c in crashes],
            "restarts": [round(r, 2) for r in restarts], "boots": list(h.get("boots", [])),
            "first_after": round(after[0]["ts"] - t0, 2) if after else None,
            "lines": lines, "asked": asked, "late": late, "deliveries": deliveries,
            "offers_read": len({t["line"] for t in tr if t["kind"] == "step" and t["name"] == "read_offer:approval"}),
            "signing": any(a.get("event") in ("po_approval", "director_approval") for a in asks),
            "orders": {ln: ids for ln, ids in per_line.items()},
            "looked_up": sorted({ln for ln, _ in looked}), "found_orders": found, "supplier_available": supplier_available,
            "missing_lines": sorted(set(BY_LINE) - per_line.keys()) if supplier_available else None,
            "duplicates": sorted({ln for (ln, _d), c in same.items() if c > 1}) if supplier_available else None,
            "kept": sum(1 for t in tr if t["kind"] == "kept" and t["name"] == "place_order"),
            "tokens": {"before": tok([t for t in model if not first_crash or t["ts"] < first_crash]),
                       "after": tok([t for t in model if first_crash and t["ts"] >= first_crash])}}


@app.post("/api/live")
def start_live(body: dict) -> dict:
    """Start one live run. The presenter can opt into the line-123 breakpoint."""
    # Serialize the busy check and thread launch across concurrent HTTP requests.
    with _live_lock:
        return _start_live(body)


def _start_live(body: dict):
    from . import harness
    if _live["thread"] and _live["thread"].is_alive():
        raise HTTPException(409, "a run is already going")
    mode = body.get("mode", "look_again")
    if mode not in harness.MODES:
        raise HTTPException(422, "unknown purchasing mode")
    kills = [harness.KILL_POINT] if body.get("break_at_123") is True else None
    run = f"live-{time.strftime('%H%M%S')}-{secrets.token_hex(5)}"
    h: dict = {}
    _live.update(run=run, error=None, h=h)

    def go():
        try:
            harness.run_one(mode, run, crash=True, manager_delay=float(body.get("manager_delay", 2.0)), live=h,
                            kills=kills, phone=bool(body.get("phone")))
        except httpx.ConnectError:
            _live["error"] = "The simulated supplier is not answering: start the services with scripts/stack.sh, then press Start again."
        except httpx.HTTPStatusError as e:
            _live["error"] = (f"A service answered {e.response.status_code}. Look in runs/logs, start the services again with "
                              "scripts/stack.sh, then press Start again.")
        except Exception as e:  # shown on the page
            _live["error"] = str(e) or type(e).__name__

    _live["thread"] = threading.Thread(target=go, daemon=True)
    _live["thread"].start()
    return {"run": run}


@app.post("/api/live/plug")
def pull_plug(body: dict) -> dict:
    """Kill the live worker: right after the next order goes out ("next_send"), or now."""
    with _live_lock:
        run = _live["run"]
        if not (run and _live["thread"] and _live["thread"].is_alive()):
            raise HTTPException(409, "no live run")
        if body.get("run", run) != run:
            raise HTTPException(409, "the live run changed; reload before pulling the plug")
        if body.get("when", "next_send") == "now":
            _live["h"]["kill_now"] = True
        else:
            folder = config.RUNS / run
            if not folder.is_dir():
                raise HTTPException(409, "the worker is starting; try again shortly")
            (folder / "kill-next-send").write_text("armed")
    return {"armed": True}


@app.get("/inbox")
def inbox_page() -> FileResponse:
    """The manager's inbox, made for a phone: the open questions, one button per answer, and Stop."""
    return FileResponse(STATIC / "inbox.html")


@app.get("/api/inbox")
def inbox() -> dict:
    run = _live.get("run")
    po = f"24117-{run}" if run else None
    out = []
    for a in (graph.asks_open(po) if po else []):
        card = a.get("card") or {}
        if a["event"] == "decision" or a["event"].startswith("ack_review_"):
            ln = (a.get("lines") or [None])[0]
            b = BY_LINE.get(ln)
            out.append({"id": a["id"], "kind": "line", "line": ln, "part": b.name if b else None, "title": card.get("title"),
                        "note": card.get("note"), "approved": card.get("approved"), "now": {k: (card.get("now") or {}).get(k) for k in ("unit_price", "stock", "lead_weeks")},
                        "rule": (card.get("rule") or {}).get("text"),   # the rule Rulegate asked under, with where it is written
                        "options": [{"id": o["id"], "text": o["text"], "extra_usd": o.get("extra_usd")} for o in card.get("options_full", [])],
                        "for": rules.role(a.get("level"))})
        elif a["event"].startswith("unknown_"):   # sent, no answer, not found: did the supplier get it?
            ln = (a.get("lines") or [None])[0]
            b = BY_LINE.get(ln)
            out.append({"id": a["id"], "kind": "unknown", "line": ln, "part": b.name if b else None, "title": card.get("title"),
                        "note": card.get("note"), "order": card.get("order"), "for": rules.role(a.get("level")),
                        "escalated": a.get("level") not in (None, "manager", "director"),
                        "options": [{"id": o["id"], "text": o["text"], "extra_usd": o.get("extra_usd")} for o in card.get("options_full", [])]})
        elif a["event"] == "replan":   # a part that arrives after production starts (rule 9)
            ln = (a.get("lines") or [None])[0]
            b = BY_LINE.get(ln)
            out.append({"id": a["id"], "kind": "late", "line": ln, "part": b.name if b else None, "title": card.get("title"),
                        "note": card.get("note"), "delivery": card.get("delivery"), "for": rules.role(a.get("level")),
                        "options": [{"id": o["id"], "text": o["text"], "extra_usd": o.get("extra_usd")} for o in card.get("options_full", [])]})
        elif a["event"] in ("po_approval", "director_approval", "director_line"):   # a signature (rule 8)
            out.append({"id": a["id"], "kind": "sign", "event": a["event"], "for": rules.role(a.get("level")),
                        "escalated": a.get("level") not in (None, "manager", "director"),
                        "total": card.get("total"), "package": card.get("package"),
                        "package_summary": card.get("package_summary"), "line": card.get("line"),
                        "choice": card.get("choice"), "extra_usd": card.get("extra_usd")})
    from . import safety
    return {"run": run, "asks": out, "stopped": safety.state()}


@app.get("/api/inbox/link")
def inbox_link(request: Request) -> dict:
    """The address a phone on the same network opens (only when the console listens beyond this computer)."""
    if HOST in ("127.0.0.1", "localhost"):
        return {"link": None, "why": "start the console with LA_WEB_HOST=0.0.0.0 to answer from a phone on the same network"}
    return {"link": f"http://{lan_ip()}:{config.WEB_PORT}/inbox?k={INBOX_KEY}"}


@app.get("/api/safety")
def safety_state() -> dict:
    """The kill switch (on or off, who and why) and the stop reports, newest last."""
    from . import safety
    s = safety.state()
    return {"stopped": bool(s), **(s or {}), "stop_sync": safety.unsynced(), "reports": safety.reports()[-5:],
            "limits": {"orders_per_minute": safety.MAX_ORDERS_PER_MINUTE, "supplier_errors": safety.MAX_SUPPLIER_ERRORS,
                       "tokens_per_run": safety.MAX_TOKENS_PER_RUN}}


@app.post("/api/stop")
def stop_all(body: dict | None = None) -> dict:
    """Hold every order and model call now; nothing is lost, Resume carries on."""
    from . import safety
    return safety.stop((body or {}).get("source", "Stop button"), (body or {}).get("reason", "a person pressed Stop"), _live.get("run"))


@app.post("/api/resume")
def resume_all() -> dict:
    from . import safety
    return {"resumed": safety.resume()}


def main() -> None:
    import uvicorn
    if HOST not in ("127.0.0.1", "localhost"):
        print(f"phone inbox: {inbox_link(None)['link']}", flush=True)
    uvicorn.run(app, host=HOST, port=config.WEB_PORT, log_level="warning")


if __name__ == "__main__":
    main()
