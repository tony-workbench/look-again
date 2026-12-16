"""Simulated e-bike parts supplier (sandbox), with a usual and a second approved supplier.

What the simulation offers (our own design, not a copy of any real supplier's API):
- product lookup by manufacturer part number (price, stock, lead time, packaging, MOQ)
- order submit with PO number and per-line customer reference, and NO idempotency key
- order lookup by PO number
- order id -1 means "will be processed soon, no need to resubmit"
- 429 with Retry-After above 120 requests per minute
- calls can be made to hang past the client's 3 s timeout, and an order request to be lost

Every world (one per run) is isolated, so a batch can run in parallel.
Everything here is simulated and labelled so in the UI.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from collections import deque

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from . import config
from .bom import BOM

app = FastAPI(title="Simulated supplier (sandbox)")
_lock = threading.Lock()
_db = sqlite3.connect(str(config.RUNS / "distributor.db"), check_same_thread=False)
_db.executescript(
    """
    CREATE TABLE IF NOT EXISTS world(id TEXT PRIMARY KEY, cfg TEXT);
    CREATE TABLE IF NOT EXISTS product(world TEXT, dist TEXT, mpn TEXT, data TEXT,
        PRIMARY KEY(world, dist, mpn));
    CREATE TABLE IF NOT EXISTS orders(id INTEGER PRIMARY KEY AUTOINCREMENT, world TEXT, dist TEXT,
        po TEXT, line INTEGER, customer_ref TEXT, mpn TEXT, qty INTEGER, unit_price REAL,
        status TEXT, visible_at REAL, created REAL, truth TEXT, ship_now INTEGER,
        backorder INTEGER, lead_weeks INTEGER, charged_price REAL);
    CREATE TABLE IF NOT EXISTS calls(world TEXT, ts REAL, kind TEXT, path TEXT, status INTEGER);
    CREATE TABLE IF NOT EXISTS delivery(order_id INTEGER PRIMARY KEY, world TEXT, eta_ship REAL, eta_back REAL,
        expedites INTEGER DEFAULT 0, expedite_paid REAL DEFAULT 0, expedited_week REAL);
    CREATE INDEX IF NOT EXISTS orders_po ON orders(world, po, line);
    CREATE INDEX IF NOT EXISTS calls_world ON calls(world, ts);
    CREATE INDEX IF NOT EXISTS delivery_world ON delivery(world);
    """
)
_windows: dict[str, deque] = {}

ALT_DIST = "alt"   # a second authorized distributor (approved alternate source)


def _fp(d: dict) -> str:
    keys = ("unit_price", "stock", "lead_weeks", "packaging", "moq")
    return hashlib.sha1(json.dumps({k: d[k] for k in keys}, sort_keys=True).encode()).hexdigest()[:12]


def _offer(world: str, dist: str, mpn: str) -> dict | None:
    row = _db.execute("SELECT data FROM product WHERE world=? AND dist=? AND mpn=?",
                      (world, dist, mpn)).fetchone()
    return json.loads(row[0]) if row else None


def _put(world: str, dist: str, mpn: str, d: dict) -> None:
    d["fingerprint"] = _fp(d)
    _db.execute("INSERT OR REPLACE INTO product VALUES(?,?,?,?)", (world, dist, mpn, json.dumps(d)))


def _cfg(world: str) -> dict:
    row = _db.execute("SELECT cfg FROM world WHERE id=?", (world,)).fetchone()
    if not row:
        raise HTTPException(404, f"unknown world {world}")
    return json.loads(row[0])


def _log(world: str, kind: str, path: str, status: int) -> None:
    _db.execute("INSERT INTO calls VALUES(?,?,?,?,?)", (world, time.time(), kind, path, status))
    _db.commit()


def _rate_limited(world: str) -> float | None:
    """Sliding window; returns seconds to wait if over the limit."""
    win = config.scaled(config.RATE_WINDOW_S)
    q = _windows.setdefault(world, deque())
    now = time.time()
    while q and now - q[0] > win:
        q.popleft()
    if len(q) >= config.RATE_LIMIT_PER_WINDOW:
        return max(0.05, win - (now - q[0]))
    q.append(now)
    return None


@app.post("/admin/world")
def create_world(body: dict) -> dict:
    """Create (or reset) a world: every BOM part at the primary distributor with ample stock,
    approved alternates (lines marked alt in the BOM) at the second supplier."""
    world = body["world"]
    with _lock:
        for t in ("product", "orders", "calls"):
            _db.execute(f"DELETE FROM {t} WHERE world=?", (world,))
        _db.execute("INSERT OR REPLACE INTO world VALUES(?,?)", (world, json.dumps(body.get("cfg", {}))))
        for b in BOM:
            _put(world, "dk", b.mpn, {
                "mpn": b.mpn, "dist": "dk", "manufacturer": b.manufacturer,
                "unit_price": b.approved_price, "stock": max(b.qty * 4, 2000),
                "lead_weeks": 0, "packaging": "Carton" if b.qty < 3000 else "Pallet",
                "moq": 1, "description": b.description, "status": "Active"})
            if b.alt:
                _put(world, ALT_DIST, b.mpn, {
                    "mpn": b.mpn, "dist": ALT_DIST, "manufacturer": b.manufacturer,
                    "unit_price": round(b.approved_price * 1.075, 4), "stock": max(b.qty * 2, 1000),
                    "lead_weeks": 0, "packaging": "Carton", "moq": 1,
                    "description": b.description, "status": "Active"})
        _db.execute("DELETE FROM delivery WHERE world=?", (world,))
        _db.commit()
    return {"world": world, "products": len(BOM)}


@app.post("/admin/change")
def change(body: dict) -> dict:
    """Apply simulated world changes while the worker is down (shown as 'simulated' in the UI).
    body: {world, changes: [{dist, mpn, set: {...}}], cfg: {...merge into world cfg}}"""
    world = body["world"]
    with _lock:
        cfg = _cfg(world)
        for ch in body.get("changes", []):
            d = _offer(world, ch.get("dist", "dk"), ch["mpn"])
            if d is None:
                raise HTTPException(404, ch["mpn"])
            d.update(ch["set"])
            _put(world, ch.get("dist", "dk"), ch["mpn"], d)
        cfg.update(body.get("cfg", {}))
        _db.execute("UPDATE world SET cfg=? WHERE id=?", (json.dumps(cfg), world))
        _db.commit()
    return {"ok": True}


def _world(req: Request) -> str:
    w = req.headers.get("X-World")
    if not w:
        raise HTTPException(400, "X-World header required")
    return w


def _maybe_hang(world: str, kind: str, line: int | None, what: str = "hang") -> bool:
    """`hang`: the call answers only after the client's timeout (an order still lands).
    `lose`: the same, and the request is then lost (an order never lands)."""
    key = f"{kind}:{line}"
    with _lock:  # one sqlite connection is shared by all request threads
        cfg = _cfg(world)
        hangs = cfg.get(what, {})
        left = hangs.get(key, 0)
        if left > 0:
            hangs[key] = left - 1
            cfg[what] = hangs
            _db.execute("UPDATE world SET cfg=? WHERE id=?", (json.dumps(cfg), world))
            _db.commit()
    if left > 0:
        time.sleep(config.scaled(config.CLIENT_TIMEOUT_S) * 3)
    return left > 0


def _unavailable(world: str, kind: str, path: str):
    """While the world's cfg says the supplier is down, every call gets 503 (nothing is processed)."""
    with _lock:
        until = _cfg(world).get("down_until", 0)
        if time.time() < until:
            _log(world, kind, path, 503)
            return JSONResponse({"error": "supplier unavailable"}, status_code=503,
                                headers={"Retry-After": f"{until - time.time():.3f}"})
    return None


@app.get("/products/{mpn:path}", response_model=None)
def product(mpn: str, req: Request, dist: str = "dk", line: int | None = None) -> dict | Response:
    world = _world(req)
    if (down := _unavailable(world, "product", mpn)) is not None:
        return down
    with _lock:
        wait = _rate_limited(world)
        if wait is not None:
            _log(world, "product", mpn, 429)
            return JSONResponse({"error": "rate limit"}, status_code=429,
                                headers={"Retry-After": f"{wait:.3f}"})
    _maybe_hang(world, "product", line)
    with _lock:
        d = _offer(world, dist, mpn)
        _log(world, "product", mpn, 200 if d else 404)
    if d is None:
        raise HTTPException(404, "not stocked here")
    return d


@app.post("/orders", response_model=None)
def submit(body: dict, req: Request) -> dict | Response:
    world = _world(req)
    if (down := _unavailable(world, "order", str(body.get("line")))) is not None:
        return down
    _maybe_hang(world, "order", body.get("line"))
    if _maybe_hang(world, "order", body.get("line"), "lose"):
        return JSONResponse({"error": "request lost"}, status_code=504)   # the client gave up long ago
    with _lock:
        cfg = _cfg(world)
        dist = body.get("dist", "dk")
        d = _offer(world, dist, body["mpn"])
        if d is None:
            raise HTTPException(404, "not stocked here")
        qty = int(body["qty"])
        # Conditions the buyer may send with an order: the highest unit price it accepts and whether a
        # backorder is allowed. Checked here, in the same lock that takes the stock, so a price or stock
        # change between the buyer's last read and this order is refused instead of taken.
        cap, bo_ok = body.get("max_unit_price"), body.get("backorder_ok")
        if (cap is not None and d["unit_price"] > float(cap) + 1e-9) or (bo_ok is False and d["stock"] < qty):
            _log(world, "order", body["customer_ref"], 409)
            _db.commit()
            return JSONResponse({"error": "conditions changed", "unit_price": d["unit_price"], "stock": d["stock"]},
                                status_code=409)
        ship_now = min(qty, d["stock"])
        back = qty - ship_now
        d["stock"] -= ship_now
        _put(world, dist, body["mpn"], d)
        truth = {"unit_price": d["unit_price"], "stock_before": ship_now + d["stock"],
                 "lead_weeks": d["lead_weeks"], "packaging": d["packaging"], "moq": d["moq"]}
        processing = body.get("line") in cfg.get("processing_lines", [])
        now = time.time()
        visible = now + (config.scaled(config.PROCESSING_WAIT_S) if processing else 0)
        cur = _db.execute(
            "INSERT INTO orders(world,dist,po,line,customer_ref,mpn,qty,unit_price,status,visible_at,"
            "created,truth,ship_now,backorder,lead_weeks,charged_price) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (world, dist, body["po"], body["line"], body["customer_ref"], body["mpn"], qty,
             body["unit_price"], "open", visible, now, json.dumps(truth), ship_now, back,
             d["lead_weeks"] if back else 0, d["unit_price"]))
        oid = cur.lastrowid
        t = config.TRANSIT_WEEKS.get(dist, 1)   # weeks from shipping to our dock; a backorder ships after its lead time
        _db.execute("INSERT INTO delivery(order_id,world,eta_ship,eta_back) VALUES(?,?,?,?)",
                    (oid, world, t, (d["lead_weeks"] + t) if back else None))
        _log(world, "order", body["customer_ref"], 200)
        _db.commit()
    return {"order_id": -1 if processing else oid, "status": "processing" if processing else "accepted",
            "ship_now": ship_now, "backorder": back, "lead_weeks": d["lead_weeks"] if back else 0,
            "charged_unit_price": d["unit_price"]}


@app.get("/orders", response_model=None)
def lookup(req: Request, po: str, line: int | None = None, dist: str | None = None) -> dict | Response:
    world = _world(req)
    if (down := _unavailable(world, "lookup", str(line))) is not None:
        return down
    with _lock:
        q = "SELECT id,dist,line,customer_ref,mpn,qty,unit_price,status,visible_at,ship_now,backorder,lead_weeks,charged_price FROM orders WHERE world=? AND po=?"
        args: list = [world, po]
        if line is not None:
            q += " AND line=?"
            args.append(line)
        if dist:
            q += " AND dist=?"
            args.append(dist)
        rows = _db.execute(q, args).fetchall()
        _log(world, "lookup", f"{po}:{line}", 200)
    now = time.time()
    out = []
    for r in rows:
        if r[8] > now:
            out.append({"order_id": -1, "line": r[2], "dist": r[1], "status": "processing"})
            continue
        out.append({"order_id": r[0], "dist": r[1], "line": r[2], "customer_ref": r[3], "mpn": r[4],
                    "qty": r[5], "unit_price": r[6], "status": r[7], "ship_now": r[9],
                    "backorder": r[10], "lead_weeks": r[11], "charged_unit_price": r[12]})
    return {"orders": out}


@app.get("/acks", response_model=None)
def acks(req: Request, po: str) -> dict | Response:
    """Order acknowledgements in arrival order, read by asking (the fallback when pub/sub is not there)."""
    world = _world(req)
    if (down := _unavailable(world, "acks", po)) is not None:
        return down
    return {"acks": _ack_feed(world, po, "acks")}


PUBSUB = "pubsub"   # the pub/sub component: Catalyst's managed one, or components/pubsub.yaml locally


@app.post("/acks/publish", response_model=None)
def publish_acks(req: Request, po: str, nonce: str = "") -> dict | Response:
    """Send the PO's acknowledgements to the topic `acks` through Dapr pub/sub, in arrival order
    (late ones last and out of order, some twice), each tagged with the buyer's id for this sending
    and its place in it. The buyer subscribes before it asks; asking again sends them all again. Answers at once and publishes on its own thread; published 0 with a reason when there is no Dapr client."""
    world = _world(req)
    if (down := _unavailable(world, "acks", po)) is not None:
        return down
    feed = _ack_feed(world, po, "acks_publish")
    topic = "acks"   # one topic for every PO: the managed broker allows ten
    if not feed:
        return {"published": 0, "of": 0, "topic": topic}
    try:
        from dapr.clients import DaprClient
    except ImportError as e:   # no Dapr here: the buyer falls back to asking
        return {"published": 0, "of": len(feed), "why": f"{type(e).__name__}: {str(e)[:120]}"}

    def msg(i, a):
        return json.dumps({"po": po, "nonce": nonce, "seq": i, "n": len(feed), "ack": a})

    def send_all():   # on its own thread: through a remote sidecar each send is a round trip, longer than
        t0, sent = time.time(), 0   # the buyer waits for this answer. The buyer subscribed before it asked; it counts what
        try:               # arrives, asks again once if any is missing, and then reads the acks by asking
            with DaprClient() as c:
                for i, a in enumerate(feed):
                    sent = i
                    c.publish_event(pubsub_name=PUBSUB, topic_name=topic, data_content_type="application/json",
                                    data=msg(i, a))
            print(f"acks for {po}: {len(feed)} published in {time.time() - t0:.1f} s", flush=True)
        except Exception as e:   # noqa: BLE001
            from . import outbox
            if outbox.refused_for_quota(e):   # kept as CloudEvents, published when the plan allows
                for i, a in enumerate(feed[sent:], start=sent):
                    outbox.publish(PUBSUB, topic, msg(i, a))
            print(f"acks for {po}: publishing stopped: {type(e).__name__}", flush=True)
    threading.Thread(target=send_all, daemon=True).start()
    return {"published": len(feed), "of": len(feed), "topic": topic}


def _ack_feed(world: str, po: str, kind: str) -> list[dict]:
    """The acknowledgements as they arrive. The world config can make some arrive late and out
    of order, and some arrive twice."""
    with _lock:
        cfg = _cfg(world)
        rows = _db.execute("SELECT id,dist,line,qty,charged_price,visible_at FROM orders WHERE world=? AND po=? ORDER BY id",
                           (world, po)).fetchall()
        _log(world, kind, po, 200)
    now = time.time()
    late = set(cfg.get("late_acks", []))
    dupes = set(cfg.get("dup_acks", []))
    notes = set(cfg.get("note_price_acks", []))
    up = {int(k): v for k, v in cfg.get("ack_up", {}).items()}   # line: percent the supplier confirms above the order
    unlined = set(cfg.get("unlined_acks", []))   # acks that name the part, not the PO line
    on_time, delayed = [], []
    for oid, dist, line, qty, price, vis in rows:
        if vis > now:
            continue
        a = {"order_id": oid, "dist": dist, "line": line, "qty": qty, "unit_price": price, "note": ""}
        if line in notes:
            a["unit_price"] = None
            a["note"] = f"Price confirmed at USD {price} per unit at time of shipment."
        if line in unlined:
            b = next(x for x in BOM if x.line == line)
            a["line"] = None
            a["note"] = f"Re your PO: {b.description}, {qty} pcs confirmed. Our ref {oid}."
        if line in up:
            a["unit_price"] = None
            a["note"] = (f"Confirmed {qty} pcs. Raw-material surcharge applies: USD {round(price * (1 + up[line] / 100), 4)} "
                         "per unit on this order.")
        (delayed if line in late else on_time).append(a)
        if line in dupes:
            delayed.append(dict(a))
    delayed.sort(key=lambda a: (-a["line"], a["order_id"]))  # arrive out of order
    return on_time + delayed


def _deliveries(world: str, po: str) -> list[dict]:
    """Where each order of a PO is: pieces received so far and the week the rest arrive, counted in
    supplier weeks (config.WEEK_S) from week 0, the day the PO's orders went out. A run compresses
    that day into minutes, so week 0 is the moment the buyer first asks where the PO is; before
    that nothing has shipped. A slip in the world config is announced in week 1 and moves the
    shipment later; an expedite brings what is still to come to one week after it was paid for."""
    cfg = _cfg(world)
    started = (cfg.get("tracking") or {}).get(po)
    slips = {int(k): v for k, v in (cfg.get("slips") or {}).items()}
    rows = _db.execute("SELECT o.id,o.dist,o.line,o.qty,o.ship_now,o.backorder,o.created,o.charged_price,"
                       "d.eta_ship,d.eta_back,d.expedites,d.expedite_paid,d.expedited_week FROM orders o "
                       "JOIN delivery d ON d.order_id=o.id WHERE o.world=? AND o.po=? ORDER BY o.id", (world, po)).fetchall()
    now, out = time.time(), []
    for oid, dist, line, qty, ship_now, back, created, price, eta_s, eta_b, exp_n, exp_paid, exp_w in rows:
        w = (now - started) / config.WEEK_S if started else 0.0
        slipped = line in slips and w >= 1
        promised = max(eta_s, eta_b or 0)
        eta_s2 = eta_s + (slips[line] if slipped else 0)
        if exp_w is not None:   # what was still to come arrives a week after the expedite
            eta_s2 = min(eta_s2, max(exp_w + 1, eta_s))
            eta_b = None if eta_b is None else min(eta_b, max(exp_w + 1, eta_s))
        got = (ship_now if w >= eta_s2 else 0) + (back if eta_b is not None and w >= eta_b else 0)
        out.append({"order_id": oid, "dist": dist, "line": line, "qty": qty, "received": got,
                    "eta_week": round(max(eta_s2, eta_b or 0), 2), "promised_week": round(promised, 2),
                    "week_now": round(w, 2), "slipped": slipped, "expedites": exp_n, "expedite_paid": round(exp_paid, 2),
                    "unit_price": price})
    return out


@app.get("/deliveries", response_model=None)
def deliveries(req: Request, po: str) -> dict | Response:
    world = _world(req)
    if (down := _unavailable(world, "deliveries", po)) is not None:
        return down
    _maybe_hang(world, "deliveries", None)
    with _lock:
        cfg = _cfg(world)
        if po not in (cfg.get("tracking") or {}):   # the buyer's first look: week 0 starts now
            cfg["tracking"] = {**(cfg.get("tracking") or {}), po: time.time()}
            _db.execute("UPDATE world SET cfg=? WHERE id=?", (json.dumps(cfg), world))
            _db.commit()
        out = _deliveries(world, po)
        _log(world, "deliveries", po, 200)
    return {"po": po, "orders": out}


@app.post("/orders/{order_id}/expedite", response_model=None)
def expedite(order_id: int, body: dict, req: Request) -> dict | Response:
    """Pay to expedite what is still to come of one order. Each call is charged: sending it twice
    pays twice, so the buyer looks the order up before it asks again."""
    world = _world(req)
    if (down := _unavailable(world, "expedite", str(order_id))) is not None:
        return down
    with _lock:
        row = _db.execute("SELECT o.po,o.line FROM orders o WHERE o.world=? AND o.id=?", (world, order_id)).fetchone()
        if row is None:
            raise HTTPException(404, "no such order")
        cur = next(x for x in _deliveries(world, row[0]) if x["order_id"] == order_id)
    _maybe_hang(world, "expedite", row[1])
    if _maybe_hang(world, "expedite", row[1], "lose"):
        return JSONResponse({"error": "request lost"}, status_code=504)
    with _lock:
        left = cur["qty"] - cur["received"]
        fee = round(float(body["fee_per_unit"]) * left, 2)
        _db.execute("UPDATE delivery SET expedites=expedites+1, expedite_paid=expedite_paid+?, expedited_week=? "
                    "WHERE order_id=?", (fee, cur["week_now"], order_id))
        _db.commit()
        _log(world, "expedite", str(order_id), 200)
    return {"order_id": order_id, "charged_usd": fee, "pieces": left, "eta_week": round(cur["week_now"] + 1, 2)}


@app.get("/admin/orders")
def all_orders(world: str) -> dict:
    """For scoring and the UI only (the workflow never calls this)."""
    with _lock:
        rows = _db.execute("SELECT id,dist,po,line,customer_ref,mpn,qty,unit_price,status,created,truth,ship_now,backorder,lead_weeks,charged_price FROM orders WHERE world=? ORDER BY id", (world,)).fetchall()
    keys = ["order_id", "dist", "po", "line", "customer_ref", "mpn", "qty", "unit_price", "status",
            "created", "truth", "ship_now", "backorder", "lead_weeks", "charged_unit_price"]
    exp = dict(_db.execute("SELECT order_id, expedites FROM delivery WHERE world=?", (world,)).fetchall())
    out = []
    for r in rows:
        d = dict(zip(keys, r))
        d["truth"] = json.loads(d["truth"])
        d["expedites"] = exp.get(d["order_id"], 0)
        out.append(d)
    return {"orders": out}


@app.get("/admin/calls")
def calls(world: str) -> dict:
    with _lock:
        rows = _db.execute("SELECT ts,kind,path,status FROM calls WHERE world=? ORDER BY ts", (world,)).fetchall()
    return {"calls": [dict(zip(["ts", "kind", "path", "status"], r)) for r in rows]}


@app.get("/admin/offer", response_model=None)
def offer(world: str, mpn: str, dist: str = "dk") -> dict | None:
    with _lock:
        return _offer(world, dist, mpn)


def main() -> None:
    import uvicorn
    host, port = config.DIST_URL.split("//")[1].split(":")
    uvicorn.run(app, host=host, port=int(port), log_level="warning")


if __name__ == "__main__":
    main()
