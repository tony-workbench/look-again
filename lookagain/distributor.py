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
import importlib.util
import json
import sqlite3
import threading
import time
from collections import deque
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from . import config, schemas
from .bom import BOM, BomLine
from .log import error_code, log
from .schemas import (
    ApiError,
    ChangeIn,
    ExpediteIn,
    ExpediteOut,
    Health,
    Ok,
    OrderIn,
    OrderOut,
    PublishOut,
    WorldIn,
    WorldOut,
)

app = FastAPI(title="Simulated supplier (sandbox)")
schemas.add_error_handlers(app, "supplier")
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
# shortcut: the rate-limit window is in memory, so restarting the supplier empties it; its orders are in SQLite.
_windows: dict[str, deque] = {}

ALT_DIST = "alt"  # a second authorized distributor (approved alternate source)


def _fp(d: dict) -> str:
    keys = ("unit_price", "stock", "lead_weeks", "packaging", "moq")
    return hashlib.sha1(json.dumps({k: d[k] for k in keys}, sort_keys=True).encode()).hexdigest()[:12]


def _offer(world: str, dist: str, mpn: str) -> dict | None:
    row = _db.execute("SELECT data FROM product WHERE world=? AND dist=? AND mpn=?", (world, dist, mpn)).fetchone()
    return json.loads(row[0]) if row else None


def _put(world: str, dist: str, mpn: str, d: dict) -> None:
    d["fingerprint"] = _fp(d)
    _db.execute("INSERT OR REPLACE INTO product VALUES(?,?,?,?)", (world, dist, mpn, json.dumps(d)))


def _cfg(world: str) -> dict:
    row = _db.execute("SELECT cfg FROM world WHERE id=?", (world,)).fetchone()
    if not row:
        raise ApiError(404, "NO_SUCH_WORLD", "no world with that name; create it first")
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


def _refused(status: int, code: str, detail: str, headers: dict | None = None, **facts: float) -> JSONResponse:
    """An answer that is part of the supplier's behaviour (busy, down, conditions changed)."""
    return JSONResponse({"detail": detail, "code": code, **facts}, status_code=status, headers=headers)


def _first_offer(b: BomLine, dist: str) -> dict:
    """A part as a new world offers it: ample stock at the approved price, the second supplier 7.5 % dearer."""
    usual = dist == "dk"
    return {
        "mpn": b.mpn,
        "dist": dist,
        "manufacturer": b.manufacturer,
        "unit_price": b.approved_price if usual else round(b.approved_price * 1.075, 4),
        "stock": max(b.qty * 4, 2000) if usual else max(b.qty * 2, 1000),
        "lead_weeks": 0,
        "packaging": "Pallet" if usual and b.qty >= 3000 else "Carton",
        "moq": 1,
        "description": b.description,
        "status": "Active",
    }


def _forget(world: str) -> None:
    for t in ("product", "orders", "calls", "delivery"):
        _db.execute(f"DELETE FROM {t} WHERE world=?", (world,))


@app.get("/health")
def health() -> Health:
    return schemas.health("supplier")


@app.post("/admin/world")
def create_world(body: WorldIn) -> WorldOut:
    """Create (or reset) a world: every BOM part at the primary distributor with ample stock,
    approved alternates (lines marked alt in the BOM) at the second supplier."""
    cfg = body.cfg.model_dump(exclude_none=True)
    with _lock:
        _forget(body.world)
        _db.execute("INSERT OR REPLACE INTO world VALUES(?,?)", (body.world, json.dumps(cfg)))
        for b in BOM:
            for dist in ("dk", ALT_DIST) if b.alt else ("dk",):
                _put(body.world, dist, b.mpn, _first_offer(b, dist))
        _db.commit()
    return WorldOut(world=body.world, products=len(BOM))


@app.delete("/admin/world/{world}")
def delete_world(world: str) -> Ok:
    """Remove everything kept for one run (python -m lookagain.forget asks for this)."""
    with _lock:
        _forget(world)
        _db.execute("DELETE FROM world WHERE id=?", (world,))
        _db.commit()
        _windows.pop(world, None)
    return Ok()


@app.post("/admin/change")
def change(body: ChangeIn) -> Ok:
    """Apply simulated world changes while the worker is down (shown as 'simulated' in the UI)."""
    with _lock:
        cfg = _cfg(body.world)
        for ch in body.changes:
            d = _offer(body.world, ch.dist, ch.mpn)
            if d is None:
                _db.rollback()  # nothing of a half-applied change stays for the next request's commit
                raise ApiError(404, "NOT_STOCKED", f"{ch.mpn} is not stocked here")
            d.update(ch.set.model_dump(exclude_none=True))
            _put(body.world, ch.dist, ch.mpn, d)
        cfg.update(body.cfg.model_dump(exclude_none=True))
        _db.execute("UPDATE world SET cfg=? WHERE id=?", (json.dumps(cfg), body.world))
        _db.commit()
    return Ok()


def _world(req: Request) -> str:
    w = req.headers.get("X-World")
    if not w:
        raise ApiError(400, "NO_WORLD", "send the X-World header")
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


def _unavailable(world: str, kind: str, path: str) -> Response | None:
    """While the world's cfg says the supplier is down, every call gets 503 (nothing is processed)."""
    with _lock:
        until = _cfg(world).get("down_until", 0)
        if time.time() < until:
            _log(world, kind, path, 503)
            return _refused(
                503,
                "SUPPLIER_DOWN",
                "supplier unavailable",
                {"Retry-After": f"{until - time.time():.3f}"},
            )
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
            return _refused(429, "RATE_LIMIT", "too many requests", {"Retry-After": f"{wait:.3f}"})
    _maybe_hang(world, "product", line)
    with _lock:
        d = _offer(world, dist, mpn)
        _log(world, "product", mpn, 200 if d else 404)
    if d is None:
        raise ApiError(404, "NOT_STOCKED", "not stocked here")
    return d


def _conditions_fail(body: OrderIn, d: dict) -> bool:
    """Conditions the buyer may send with an order: the highest unit price it accepts and whether a
    backorder is allowed. Checked in the same lock that takes the stock, so a price or stock change
    between the buyer's last read and this order is refused instead of taken."""
    dearer = body.max_unit_price is not None and d["unit_price"] > body.max_unit_price + 1e-9
    return dearer or (body.backorder_ok is False and d["stock"] < body.qty)


def _save_order(world: str, body: OrderIn, d: dict, processing: bool) -> OrderOut:
    """Take the stock and write the order; the caller holds the lock."""
    ship_now = min(body.qty, d["stock"])
    back = body.qty - ship_now
    truth = {"unit_price": d["unit_price"], "stock_before": d["stock"]}
    truth |= {k: d[k] for k in ("lead_weeks", "packaging", "moq")}
    d["stock"] -= ship_now
    _put(world, body.dist, body.mpn, d)
    now, lead = time.time(), d["lead_weeks"] if back else 0
    row = {
        "world": world,
        **{k: getattr(body, k) for k in ("dist", "po", "line", "customer_ref", "mpn", "qty", "unit_price")},
        "status": "open",
        "visible_at": now + (config.scaled(config.PROCESSING_WAIT_S) if processing else 0),
        "created": now,
        "truth": json.dumps(truth),
        "ship_now": ship_now,
        "backorder": back,
        "lead_weeks": lead,
        "charged_price": d["unit_price"],
    }
    marks = ",".join("?" * len(row))  # the column names are the fixed ones above, never from the request
    oid = _db.execute(f"INSERT INTO orders({','.join(row)}) VALUES({marks})", tuple(row.values())).lastrowid or 0
    t = config.TRANSIT_WEEKS.get(body.dist, 1)  # weeks from shipping to our dock; a backorder ships after its lead time
    _db.execute(
        "INSERT INTO delivery(order_id,world,eta_ship,eta_back) VALUES(?,?,?,?)",
        (oid, world, t, (d["lead_weeks"] + t) if back else None),
    )
    return OrderOut(
        order_id=-1 if processing else oid,
        status="processing" if processing else "accepted",
        ship_now=ship_now,
        backorder=back,
        lead_weeks=lead,
        charged_unit_price=d["unit_price"],
    )


@app.post("/orders", response_model=OrderOut)
def submit(body: OrderIn, req: Request) -> OrderOut | Response:
    world = _world(req)
    if (down := _unavailable(world, "order", str(body.line))) is not None:
        return down
    _maybe_hang(world, "order", body.line)
    if _maybe_hang(world, "order", body.line, "lose"):
        return _refused(504, "REQUEST_LOST", "request lost")  # the client gave up long ago
    with _lock:
        cfg = _cfg(world)
        d = _offer(world, body.dist, body.mpn)
        if d is None:
            raise ApiError(404, "NOT_STOCKED", "not stocked here")
        if _conditions_fail(body, d):
            _log(world, "order", body.customer_ref, 409)
            now = {"unit_price": d["unit_price"], "stock": d["stock"]}
            return _refused(409, "CONDITIONS_CHANGED", "the price or the stock changed; nothing was ordered", **now)
        out = _save_order(world, body, d, body.line in cfg.get("processing_lines", []))
        _log(world, "order", body.customer_ref, 200)
        _db.commit()
    return out


LOOKUP = (
    *("id", "dist", "line", "customer_ref", "mpn", "qty", "unit_price", "status", "ship_now", "backorder"),
    *("lead_weeks", "charged_price"),
)


def _rows(sql: str, args: tuple) -> list[dict]:
    cur = _db.execute(sql, args)
    names = [c[0] for c in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def _order(row: dict) -> dict:
    """An order as the supplier shows it: its id and the price it charged under their public names."""
    public = {"id": "order_id", "charged_price": "charged_unit_price"}
    return {public.get(k, k): v for k, v in row.items()}


@app.get("/orders", response_model=None)
def lookup(req: Request, po: str, line: int | None = None, dist: str | None = None) -> dict | Response:
    world = _world(req)
    if (down := _unavailable(world, "lookup", str(line))) is not None:
        return down
    with _lock:
        rows = _rows(
            f"SELECT {','.join(LOOKUP)},visible_at FROM orders WHERE world=? AND po=? "
            "AND (? IS NULL OR line=?) AND (? IS NULL OR dist=?)",
            (world, po, line, line, dist, dist),
        )
        _log(world, "lookup", f"{po}:{line}", 200)
    now = time.time()
    return {
        "orders": [
            {"order_id": -1, "line": r["line"], "dist": r["dist"], "status": "processing"}
            if r.pop("visible_at") > now
            else _order(r)
            for r in rows
        ]
    }


@app.get("/acks", response_model=None)
def acks(req: Request, po: str) -> dict | Response:
    """Order acknowledgements in arrival order, read by asking (the fallback when pub/sub is not there)."""
    world = _world(req)
    if (down := _unavailable(world, "acks", po)) is not None:
        return down
    return {"acks": _ack_feed(world, po, "acks")}


ACKS = "acks"  # one topic for every PO: the managed broker allows ten
PUBSUB = "pubsub"  # the pub/sub component: Catalyst's managed one, or components/pubsub.yaml locally


def _send_acks(po: str, nonce: str, feed: list[dict]) -> None:
    """Publish on its own thread: through a remote sidecar each send is a round trip, longer than the
    buyer waits for the answer to its request. The buyer subscribed before it asked; it counts what
    arrives, asks again once if any is missing, and then reads the acks by asking."""
    from dapr.clients import DaprClient

    msgs = [json.dumps({"po": po, "nonce": nonce, "seq": i, "n": len(feed), "ack": a}) for i, a in enumerate(feed)]
    t0, sent = time.time(), 0
    try:
        with DaprClient() as c:
            for m in msgs:
                c.publish_event(pubsub_name=PUBSUB, topic_name=ACKS, data_content_type="application/json", data=m)
                sent += 1
        log("acks_published", po=po, count=len(msgs), seconds=round(time.time() - t0, 1))
    except Exception as e:  # noqa: BLE001  the buyer then reads the acks by asking
        from . import outbox

        if outbox.refused_for_quota(e):  # kept as CloudEvents, published when the plan allows
            for m in msgs[sent:]:
                outbox.publish(PUBSUB, ACKS, m)
        log("acks_publish_stopped", "error", po=po, sent=sent, of=len(msgs), code=error_code(e))


@app.post("/acks/publish", response_model=PublishOut)
def publish_acks(req: Request, po: str, nonce: str = "") -> PublishOut | Response:
    """Send the PO's acknowledgements to the topic `acks` through Dapr pub/sub, in arrival order
    (late ones last and out of order, some twice), each tagged with the buyer's id for this sending
    and its place in it. The buyer subscribes before it asks; asking again sends them all again.
    Answers at once and publishes on its own thread; published 0 with a reason when there is no Dapr client."""
    world = _world(req)
    if (down := _unavailable(world, "acks", po)) is not None:
        return down
    feed = _ack_feed(world, po, "acks_publish")
    if not feed:
        return PublishOut(published=0, of=0, topic=ACKS)
    if importlib.util.find_spec("dapr") is None:  # no Dapr here: the buyer falls back to asking
        return PublishOut(published=0, of=len(feed), why="the Dapr client is not installed")
    threading.Thread(target=_send_acks, args=(po, nonce, feed), daemon=True).start()
    return PublishOut(published=len(feed), of=len(feed), topic=ACKS)


def _ack_feed(world: str, po: str, kind: str) -> list[dict]:
    """The acknowledgements as they arrive. The world config can make some arrive late and out
    of order, and some arrive twice."""
    with _lock:
        cfg = _cfg(world)
        rows = _db.execute(
            "SELECT id,dist,line,qty,charged_price,visible_at FROM orders WHERE world=? AND po=? ORDER BY id",
            (world, po),
        ).fetchall()
        _log(world, kind, po, 200)
    now = time.time()
    late = set(cfg.get("late_acks", []))
    dupes = set(cfg.get("dup_acks", []))
    notes = set(cfg.get("note_price_acks", []))
    up = {int(k): v for k, v in cfg.get("ack_up", {}).items()}  # line: percent the supplier confirms above the order
    unlined = set(cfg.get("unlined_acks", []))  # acks that name the part, not the PO line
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
            a["note"] = (
                f"Confirmed {qty} pcs. Raw-material surcharge applies: USD {round(price * (1 + up[line] / 100), 4)} "
                "per unit on this order."
            )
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
    rows = _db.execute(
        "SELECT o.id,o.dist,o.line,o.qty,o.ship_now,o.backorder,o.charged_price,"
        "d.eta_ship,d.eta_back,d.expedites,d.expedite_paid,d.expedited_week FROM orders o "
        "JOIN delivery d ON d.order_id=o.id WHERE o.world=? AND o.po=? ORDER BY o.id",
        (world, po),
    ).fetchall()
    now, out = time.time(), []
    for oid, dist, line, qty, ship_now, back, price, eta_s, eta_b, exp_n, exp_paid, exp_w in rows:
        w = (now - started) / config.WEEK_S if started else 0.0
        slipped = line in slips and w >= 1
        promised = max(eta_s, eta_b or 0)
        eta_s2 = eta_s + (slips[line] if slipped else 0)
        if exp_w is not None:  # what was still to come arrives a week after the expedite
            eta_s2 = min(eta_s2, max(exp_w + 1, eta_s))
            eta_b = None if eta_b is None else min(eta_b, max(exp_w + 1, eta_s))
        got = (ship_now if w >= eta_s2 else 0) + (back if eta_b is not None and w >= eta_b else 0)
        out.append(
            {
                "order_id": oid,
                "dist": dist,
                "line": line,
                "qty": qty,
                "received": got,
                "eta_week": round(max(eta_s2, eta_b or 0), 2),
                "shipments": [
                    {"week": round(week, 2), "qty": n} for week, n in ((eta_s2, ship_now), (eta_b, back)) if n and week
                ],
                "promised_week": round(promised, 2),
                "week_now": round(w, 2),
                "slipped": slipped,
                "expedites": exp_n,
                "expedite_paid": round(exp_paid, 2),
                "unit_price": price,
            }
        )
    return out


@app.get("/deliveries", response_model=None)
def deliveries(req: Request, po: str) -> dict | Response:
    world = _world(req)
    if (down := _unavailable(world, "deliveries", po)) is not None:
        return down
    _maybe_hang(world, "deliveries", None)
    with _lock:
        cfg = _cfg(world)
        if po not in (cfg.get("tracking") or {}):  # the buyer's first look: week 0 starts now
            cfg["tracking"] = {**(cfg.get("tracking") or {}), po: time.time()}
            _db.execute("UPDATE world SET cfg=? WHERE id=?", (json.dumps(cfg), world))
            _db.commit()
        out = _deliveries(world, po)
        _log(world, "deliveries", po, 200)
    return {"po": po, "orders": out}


@app.post("/orders/{order_id}/expedite", response_model=ExpediteOut)
def expedite(order_id: int, body: ExpediteIn, req: Request) -> ExpediteOut | Response:
    """Pay to expedite what is still to come of one order. Each call is charged: sending it twice
    pays twice, so the buyer looks the order up before it asks again."""
    world = _world(req)
    if (down := _unavailable(world, "expedite", str(order_id))) is not None:
        return down
    with _lock:
        row = _db.execute("SELECT o.po,o.line FROM orders o WHERE o.world=? AND o.id=?", (world, order_id)).fetchone()
        if row is None:
            raise ApiError(404, "NO_SUCH_ORDER", "no such order")
    _maybe_hang(world, "expedite", row[1])
    if _maybe_hang(world, "expedite", row[1], "lose"):
        return _refused(504, "REQUEST_LOST", "request lost")
    with _lock:  # charged for what is still to come now, not before a slow answer
        cur = next(x for x in _deliveries(world, row[0]) if x["order_id"] == order_id)
        left = cur["qty"] - cur["received"]
        fee = round(body.fee_per_unit * left, 2)
        _db.execute(
            "UPDATE delivery SET expedites=expedites+1, expedite_paid=expedite_paid+?, expedited_week=? "
            "WHERE order_id=?",
            (fee, cur["week_now"], order_id),
        )
        _db.commit()
        _log(world, "expedite", str(order_id), 200)
    return ExpediteOut(order_id=order_id, charged_usd=fee, pieces=left, eta_week=round(cur["week_now"] + 1, 2))


@app.get("/admin/orders")
def all_orders(world: str) -> dict:
    """For scoring and the UI only (the workflow never calls this)."""
    with _lock:
        rows = _rows(
            "SELECT id,dist,po,line,customer_ref,mpn,qty,unit_price,status,created,truth,ship_now,backorder,"
            "lead_weeks,charged_price FROM orders WHERE world=? ORDER BY id",
            (world,),
        )
        exp = dict(_db.execute("SELECT order_id, expedites FROM delivery WHERE world=?", (world,)).fetchall())
    return {"orders": [{**_order(r), "truth": json.loads(r["truth"]), "expedites": exp.get(r["id"], 0)} for r in rows]}


@app.get("/admin/calls")
def calls(world: str) -> dict:
    with _lock:
        return {"calls": _rows("SELECT ts,kind,path,status FROM calls WHERE world=? ORDER BY ts", (world,))}


@app.get("/admin/offer", response_model=None)
def offer(world: str, mpn: str, dist: str = "dk") -> dict | None:
    with _lock:
        return _offer(world, dist, mpn)


def main() -> None:
    import uvicorn

    at = urlsplit(config.DIST_URL)
    log("supplier_started", host=at.hostname, port=at.port or 8701)
    uvicorn.run(app, host=at.hostname or "127.0.0.1", port=at.port or 8701, log_level="warning")


if __name__ == "__main__":
    main()
