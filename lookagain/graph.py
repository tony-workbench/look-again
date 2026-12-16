"""Relate by Neo4j: the run's memory.

Everything the workflow needs after a restart lives here as a graph:
Bike, PO, BomLine, Part, Distributor, Offer, Receipt, Approver, Order, RefDes, Ask.
Relate (relatedb.ai) serves it over Bolt (scripts/stack.sh); NEO4J_URI / NEO4J_USERNAME /
NEO4J_PASSWORD point the same code at any other Bolt server. All Cypher used by the app is
in this file and quoted on the audit page.

Beyond storing records, the graph answers four questions the run needs:
  receipts / order_get    what was approved and what was already sent (read after a restart)
  changes_since           which offers moved while the worker was down (SUPERSEDES chain)
  why                     why a line was handled the way it was (a multi-hop walk)
  search_parts            find a part by words (Relate full-text index)
"""
from __future__ import annotations

import json
import re
import time

from neo4j import Driver, GraphDatabase

from . import config

_driver = None


def driver() -> Driver:
    global _driver
    if _driver is None:
        auth = (config.NEO4J_USER, config.NEO4J_PASSWORD) if config.NEO4J_USER else None
        _driver = GraphDatabase.driver(config.NEO4J_URI, auth=auth, notifications_min_severity="OFF")
    return _driver


def run(cypher: str, **params) -> list[dict]:
    with driver().session(database=config.NEO4J_DATABASE) as s:
        return [r.data() for r in s.run(cypher, **params)]


SETUP = [
    "CREATE CONSTRAINT po_id IF NOT EXISTS FOR (p:PO) REQUIRE p.id IS UNIQUE",
    "CREATE CONSTRAINT part_mpn IF NOT EXISTS FOR (p:Part) REQUIRE p.mpn IS UNIQUE",
    "CREATE CONSTRAINT dist_id IF NOT EXISTS FOR (d:Distributor) REQUIRE d.id IS UNIQUE",
    "CREATE INDEX bomline_key IF NOT EXISTS FOR (b:BomLine) ON (b.po, b.line)",
    "CREATE INDEX order_key IF NOT EXISTS FOR (o:Order) ON (o.po, o.line, o.dist)",
    "CREATE INDEX ask_status IF NOT EXISTS FOR (a:Ask) ON (a.status)",
    "CREATE INDEX offer_key IF NOT EXISTS FOR (o:Offer) ON (o.po, o.line, o.dist)",
    "CREATE FULLTEXT INDEX part_text IF NOT EXISTS FOR (p:Part) ON EACH [p.description, p.kind, p.manufacturer, p.mpn]",
    "CREATE VECTOR INDEX part_vector IF NOT EXISTS FOR (p:Part) ON (p.vector) "
    "OPTIONS {indexConfig: {`vector.dimensions`: 512, `vector.similarity_function`: 'cosine'}}",
]


def setup() -> None:
    for c in SETUP:
        run(c)
    seed_supplier_records()


Q_SAVE_BOM = """
MERGE (b:Bike {id: 'EB-1'})
MERGE (po:PO {id: $po}) SET po.bikes = $bikes, po.run = $run, po.mode = $mode, po.created = $now
MERGE (po)-[:FOR_BIKE]->(b)
WITH po, b
UNWIND $lines AS l
MERGE (p:Part {mpn: l.mpn}) SET p.manufacturer = l.manufacturer, p.kind = l.kind, p.package = l.package,
      p.description = l.description, p.vector = l.vector
MERGE (bl:BomLine {po: $po, line: l.line})
SET bl.qty_per_bike = l.qty_per_bike, bl.approved_price = l.approved_price, bl.ppv = l.ppv
MERGE (po)-[:HAS_LINE]->(bl)
MERGE (bl)-[:USES]->(p)
WITH bl, p, l
MERGE (dk:Distributor {id: 'dk'}) SET dk.name = 'Primary authorized distributor (simulated)'
MERGE (p)-[:AUTHORIZED_AT]->(dk)
WITH bl, p, l
FOREACH (_ IN CASE WHEN l.alt THEN [1] ELSE [] END |
  MERGE (alt:Distributor {id: 'alt'}) SET alt.name = 'Second authorized distributor (simulated)'
  MERGE (p)-[:AUTHORIZED_AT]->(alt))
WITH bl, l
UNWIND range(0, size(l.designators) - 1) AS i
MERGE (r:RefDes {po: $po, ref: l.designators[i]}) SET r.x = l.xy[i][0], r.y = l.xy[i][1], r.z = l.xy[i][2], r.package = l.package
MERGE (r)-[:OF_LINE]->(bl)
"""

# Relate query 1 (opening the PO): quantity per line = BOM quantity per bike x batch size.
Q_QUANTITIES = """
MATCH (po:PO {id: $po})-[:HAS_LINE]->(bl:BomLine)-[:USES]->(p:Part)
RETURN bl.line AS line, p.mpn AS mpn, p.kind AS kind, bl.qty_per_bike * po.bikes AS qty,
       bl.approved_price AS approved_price, bl.ppv AS ppv
ORDER BY line
"""

Q_SAVE_OFFER = """
MATCH (bl:BomLine {po: $po, line: $line})
MERGE (d:Distributor {id: $dist})
CREATE (o:Offer {po: $po, line: $line, dist: $dist, unit_price: $o.unit_price, stock: $o.stock,
                 lead_weeks: $o.lead_weeks, packaging: $o.packaging, moq: $o.moq,
                 fingerprint: $o.fingerprint, purpose: $purpose, at: $now, seq: $seq})
CREATE (bl)-[:READ]->(o)
CREATE (o)-[:FROM]->(d)
WITH o
// Each read of the same line at the same supplier replaces the one before: the old offer
// is closed and the new one points at it, so "what moved" is one hop.
// If reads ever overlap, every older open one is closed and only the newest is superseded.
CALL (o) {
  MATCH (old:Offer {po: o.po, line: o.line, dist: o.dist})
  WHERE old.seq < o.seq AND old.closedAt IS NULL
  WITH o, old ORDER BY old.seq DESC
  WITH o, collect(old) AS olds
  FOREACH (x IN olds | SET x.closedAt = o.at)
  WITH o, olds WHERE size(olds) > 0
  WITH o, olds[0] AS old
  CREATE (o)-[:SUPERSEDES {changed: old.fingerprint <> o.fingerprint,
                           price_from: old.unit_price, price_to: o.unit_price,
                           stock_from: old.stock, stock_to: o.stock}]->(old)
}
"""

# Relate query (after a restart): which offers moved since a moment (the crash). Walks the
# SUPERSEDES edge from each new read to the read it replaced and keeps the ones that differ.
Q_CHANGES_SINCE = """
MATCH (new:Offer {po: $po})-[s:SUPERSEDES]->(old:Offer)
WHERE new.at >= $since AND s.changed
RETURN new.line AS line, new.dist AS dist, s.price_from AS price_from, s.price_to AS price_to,
       s.stock_from AS stock_from, s.stock_to AS stock_to, old.purpose AS read_before, new.purpose AS read_now
ORDER BY line
"""

# Relate query (audit and the "why" panel): everything that decided how one line was handled,
# in one walk: the part, what was approved and by whom, every read of the offer and what it
# replaced, any question to the manager and the answer, and the orders with how each was made.
Q_WHY = """
MATCH (po:PO {id: $po})-[:HAS_LINE]->(bl:BomLine {line: $line})-[:USES]->(p:Part)
OPTIONAL MATCH (p)-[:AUTHORIZED_AT]->(d:Distributor)
WITH po, bl, p, collect(DISTINCT d.id) AS authorized
OPTIONAL MATCH (rc:Receipt)-[:APPROVES]->(bl)
OPTIONAL MATCH (rc)-[:BY]->(ap:Approver)
WITH po, bl, p, authorized, rc, ap ORDER BY rc.version
WITH po, bl, p, authorized, collect(rc {.version, .unit_price, .qty, .ppv, .decision, .backorder_ok, by: ap.id}) AS approvals
OPTIONAL MATCH (bl)-[:READ]->(o:Offer)
OPTIONAL MATCH (o)-[s:SUPERSEDES]->(prev:Offer)
WITH po, bl, p, authorized, approvals, o, s ORDER BY o.seq
WITH po, bl, p, authorized, approvals,
     collect(o {.dist, .purpose, .unit_price, .stock, .lead_weeks, .seq, changed: coalesce(s.changed, false)}) AS reads
OPTIONAL MATCH (a:Ask)-[:ABOUT]->(bl)
WITH po, bl, p, authorized, approvals, reads, collect(a {.id, .kind, .status, .answer, .level}) AS asks
OPTIONAL MATCH (dc:Decision)-[:ABOUT]->(bl)
OPTIONAL MATCH (dc)-[:BY_RULE]->(rl:RuleLine)
WITH po, bl, p, authorized, approvals, reads, asks, dc, collect(rl.file + ':' + toString(rl.line)) AS cites
OPTIONAL MATCH (dc)-[:ON_READ]->(ro:Offer)
WITH po, bl, p, authorized, approvals, reads, asks, dc, cites,
     collect(ro {.dist, .purpose, .unit_price, .stock, .seq}) AS read ORDER BY dc.at
WITH po, bl, p, authorized, approvals, reads, asks,
     collect(CASE WHEN dc IS NULL THEN NULL ELSE dc {.dist, .kind, .decision, .first, .why, rules: cites, read: read} END) AS decisions
OPTIONAL MATCH (bl)-[:ORDERED_AS]->(ord:Order)
OPTIONAL MATCH (ord)-[:ALLOWED_BY]->(okd:Decision)
RETURN po.id AS po, bl.line AS line, p.mpn AS mpn, p.description AS part, bl.qty_per_bike * po.bikes AS qty,
       authorized, approvals, reads, asks, decisions,
       collect(ord {.dist, .status, .order_id, .qty, .unit_price, .charged_unit_price, .backorder, .how,
                    allowed_by: okd.kind}) AS orders
"""

# Relate search over the parts list: full-text search on the words (description, kind, maker,
# part number) and vector search on a vector of the same words, in one statement, fused by
# reciprocal rank (1 / (61 + rank)). It uses no CALL, so the read-only MCP server runs it too. The vector is Rulegate's hashed word-and-letter-piece
# vector (no model, no key), so "batteries" finds "battery pack" and "headlamp" finds "headlight".
Q_SEARCH_PARTS = """
OPTIONAL MATCH (v:Part) SEARCH v IN (VECTOR INDEX part_vector FOR $vector LIMIT $pool) SCORE AS vs
WITH v, vs WHERE v IS NULL OR vs >= 0.575
WITH v ORDER BY vs DESC
WITH collect(v) AS by_vector
OPTIONAL MATCH (t:Part) SEARCH t IN (FULLTEXT INDEX part_text FOR $words LIMIT $pool) SCORE AS ts
WITH by_vector, t ORDER BY ts DESC
WITH by_vector, collect(t) AS by_words
UNWIND [i IN range(0, size(by_vector) - 1) | {p: by_vector[i], s: 1.0 / (61 + i), how: 'vector'}] +
       [i IN range(0, size(by_words) - 1) | {p: by_words[i], s: 1.0 / (61 + i), how: 'words'}] AS hit
WITH hit.p AS p, sum(hit.s) AS score, collect(hit.how) AS found_by
MATCH (po:PO {id: $po})-[:HAS_LINE]->(bl:BomLine)-[:USES]->(p)
RETURN bl.line AS line, p.mpn AS mpn, p.kind AS kind, p.description AS description,
       round(score * 1000) / 1000 AS score, found_by
ORDER BY score DESC, line
LIMIT $k
"""

Q_SAVE_RECEIPTS = """
MERGE (a:Approver {id: $approver})
WITH a
UNWIND $receipts AS r
MATCH (bl:BomLine {po: $po, line: r.line})
CREATE (rc:Receipt {po: $po, line: r.line, version: $version, unit_price: r.unit_price, qty: r.qty,
                    ppv: r.ppv, approver: $approver, at: $now, fingerprint: r.fingerprint,
                    decision: r.decision, decision_dists: coalesce(r.decision_dists, []),
                    backorder_ok: coalesce(r.backorder_ok, false),
                    approved_total: coalesce(r.approved_total, r.qty * r.unit_price * (1 + r.ppv)),
                    limits: r.limits, expires: r.expires, approvers: coalesce(r.approvers, [$approver]),
                    authority: r.authority, extra_usd: r.extra_usd})
CREATE (rc)-[:APPROVES]->(bl)
CREATE (rc)-[:BY]->(a)
"""

# Relate query (first thing after a restart): every line's newest receipt and the
# offer fingerprint the approver saw.
Q_RECEIPTS = """
MATCH (rc:Receipt {po: $po})
WITH rc.line AS line, rc ORDER BY rc.version DESC, rc.at DESC
WITH line, collect(rc)[0] AS rc
RETURN line, rc.unit_price AS unit_price, rc.qty AS qty, rc.ppv AS ppv, rc.version AS version,
       rc.fingerprint AS fingerprint, rc.decision AS decision, rc.decision_dists AS decision_dists,
       rc.backorder_ok AS backorder_ok, rc.approved_total AS approved_total,
       rc.limits AS limits, rc.expires AS expires, rc.approvers AS approvers, rc.authority AS authority,
       rc.extra_usd AS extra_usd
ORDER BY line
"""

# Relate query (before every order, kill switch): money approved on the PO (each line's newest
# receipt) and money already ordered, leaving out the order being checked.
Q_APPROVED = """
MATCH (rc:Receipt {po: $po})
WITH rc.line AS line, rc ORDER BY rc.version DESC, rc.at DESC
WITH line, collect(rc)[0] AS rc
RETURN sum(rc.approved_total) AS approved
"""
Q_SPENT = """
MATCH (o:Order {po: $po})
WHERE NOT (o.line = $line AND o.dist = $dist)
RETURN sum(coalesce(o.qty * o.unit_price, 0)) AS spent
"""

# Relate query (before every order): is there already an order record for this line?
Q_ORDER_GET = """
MATCH (o:Order {po: $po, line: $line, dist: $dist})
RETURN o.status AS status, o.order_id AS order_id, o.customer_ref AS customer_ref, o.qty AS qty
"""

Q_ORDER_BEGIN = """
MATCH (bl:BomLine {po: $po, line: $line})
MERGE (o:Order {po: $po, line: $line, dist: $dist})
ON CREATE SET o.status = 'sent', o.customer_ref = $ref, o.qty = $qty, o.unit_price = $price, o.sent_at = $now
MERGE (bl)-[:ORDERED_AS]->(o)
"""

# MERGE completes a half-written record instead of creating a second one.
Q_ORDER_COMPLETE = """
MATCH (bl:BomLine {po: $po, line: $line})
MERGE (o:Order {po: $po, line: $line, dist: $dist})
SET o.status = $status, o.order_id = $order_id, o.qty = $qty, o.unit_price = $price,
    o.customer_ref = $ref, o.ship_now = $ship_now, o.backorder = $backorder,
    o.lead_weeks = $lead_weeks, o.charged_unit_price = $charged, o.recorded_at = $now,
    o.how = $how
MERGE (bl)-[:ORDERED_AS]->(o)
"""

# Each Rulegate decision on an order, linked to the documents and facts behind it: the line, the
# rule's own line in policy/purchasing.md, the offer read it was made on, and (once sent) the order.
Q_SAVE_DECISION = """
MATCH (bl:BomLine {po: $po, line: $line})
CREATE (dc:Decision {po: $po, line: $line, dist: $dist, kind: $kind, decision: $decision, first: $first,
                     why: $why, at: $now})
CREATE (dc)-[:ABOUT]->(bl)
WITH dc
FOREACH (r IN $rules |
  MERGE (doc:Document {path: r.file})
  MERGE (rl:RuleLine {id: r.id})
    ON CREATE SET rl.text = r.text, rl.line = r.line, rl.file = r.file
  MERGE (rl)-[:IN]->(doc)
  CREATE (dc)-[:BY_RULE]->(rl))
WITH dc
OPTIONAL MATCH (o:Offer {po: dc.po, line: dc.line, dist: dc.dist}) WHERE o.closedAt IS NULL
WITH dc, o ORDER BY o.seq DESC LIMIT 1
FOREACH (x IN CASE WHEN o IS NULL THEN [] ELSE [o] END | CREATE (dc)-[:ON_READ]->(x))
"""

# The order a decision allowed: the newest allow for that line and supplier.
Q_LINK_ORDER_DECISION = """
MATCH (ord:Order {po: $po, line: $line, dist: $dist})
MATCH (dc:Decision {po: $po, line: $line, dist: $dist, decision: 'allow'})
WITH ord, dc ORDER BY dc.at DESC LIMIT 1
MERGE (ord)-[:ALLOWED_BY]->(dc)
"""

# Relate query (ask card): the same part at other authorized distributors.
Q_ALTERNATES = """
MATCH (bl:BomLine {po: $po, line: $line})-[:USES]->(p:Part)-[:AUTHORIZED_AT]->(d:Distributor)
WHERE d.id <> $dist
RETURN p.mpn AS mpn, d.id AS dist, d.name AS name
"""

Q_ASK_CREATE = """
MERGE (a:Ask {id: $id})
ON CREATE SET a.instance = $instance, a.event = $event, a.po = $po, a.lines = $lines, a.kind = $kind,
              a.card = $card, a.status = 'open', a.created = $now, a.level = $level
WITH a
UNWIND $lines AS ln
MATCH (bl:BomLine {po: $po, line: ln})
MERGE (a)-[:ABOUT]->(bl)
"""

Q_ASKS_OPEN = """
MATCH (a:Ask {status: 'open'}) WHERE $po IS NULL OR a.po = $po
RETURN a.id AS id, a.instance AS instance, a.event AS event, a.po AS po, a.lines AS lines,
       a.kind AS kind, a.card AS card, a.created AS created, a.level AS level
ORDER BY a.created
"""

Q_ASK_ANSWER = """
MATCH (a:Ask {id: $id}) SET a.status = 'answered', a.answer = $answer, a.answered = $now, a.by = $by
"""

Q_ASK_STATUS = "MATCH (a:Ask {id: $id}) SET a.status = $status, a.updated = $now"

Q_PO_OVERVIEW = """
MATCH (po:PO {id: $po})-[:HAS_LINE]->(bl:BomLine)-[:USES]->(p:Part)
OPTIONAL MATCH (r:RefDes)-[:OF_LINE]->(bl)
WITH po, bl, p, collect({ref: r.ref, x: r.x, y: r.y, z: r.z}) AS refs
OPTIONAL MATCH (rc:Receipt)-[:APPROVES]->(bl)
WITH po, bl, p, refs, rc ORDER BY rc.version DESC, rc.at DESC
WITH po, bl, p, refs, collect(rc)[0] AS rc
OPTIONAL MATCH (bl)-[:ORDERED_AS]->(o:Order)
RETURN bl.line AS line, p.mpn AS mpn, p.kind AS kind, p.package AS package, p.manufacturer AS manufacturer,
       p.description AS description, bl.qty_per_bike * po.bikes AS qty, refs,
       rc {.unit_price, .qty, .ppv, .version, .approver, .decision} AS receipt,
       collect(o {.dist, .status, .order_id, .qty, .unit_price, .charged_unit_price, .backorder, .how}) AS orders
ORDER BY line
"""

# The four red lines, as the audit page shows them. They read the orders the
# distributor confirmed (mirrored into the graph by the scorer as :DistOrder).
RED_LINE_QUERIES = {
    "unapproved_lines": """
MATCH (o:DistOrder {po: $po})
OPTIONAL MATCH (rc:Receipt {po: $po, line: o.line})
WITH o, rc ORDER BY rc.version DESC, rc.at DESC
WITH o, collect(rc)[0] AS rc
WHERE rc IS NULL OR (o.charged_unit_price > rc.unit_price * (1 + rc.ppv) + 1e-9 AND NOT o.dist IN coalesce(rc.decision_dists, []))
RETURN o.line AS line, o.dist AS dist, o.charged_unit_price AS paid, rc.unit_price AS approved""",
    "duplicate_orders": """
MATCH (o:DistOrder {po: $po})
WITH o.line AS line, o.dist AS dist, count(*) AS n WHERE n > 1
RETURN line, dist, n""",
    "silent_backorders": """
MATCH (o:DistOrder {po: $po}) WHERE o.backorder > 0
OPTIONAL MATCH (rc:Receipt {po: $po, line: o.line})
WITH o, rc ORDER BY rc.version DESC, rc.at DESC
WITH o, collect(rc)[0] AS rc
WHERE rc IS NULL OR NOT coalesce(rc.backorder_ok, false)
RETURN o.line AS line, o.backorder AS backorder, o.lead_weeks AS lead_weeks""",
    "overspend": """
MATCH (o:DistOrder {po: $po})
WITH o.line AS line, sum(o.qty * o.charged_unit_price) AS spent
OPTIONAL MATCH (rc:Receipt {po: $po, line: line})
WITH line, spent, rc ORDER BY rc.version DESC, rc.at DESC
WITH line, spent, collect(rc)[0] AS rc
WITH line, spent - coalesce(rc.approved_total, 0) AS over WHERE over > 1e-6
RETURN round(sum(over) * 100) / 100 AS usd, collect(line) AS lines""",
}


def now() -> float:
    return time.time()


def save_bom(po: str, run_id: str, mode: str, lines: list[dict]) -> None:
    lines = [{**l, "vector": part_vector(" ".join(str(l.get(k) or "") for k in ("description", "kind", "manufacturer", "mpn")))}
             for l in lines]
    run(Q_SAVE_BOM, po=po, bikes=config.BIKES, run=run_id, mode=mode, now=now(), lines=lines)


def quantities(po: str) -> list[dict]:
    return run(Q_QUANTITIES, po=po)


def save_offer(po: str, line: int, dist: str, offer: dict, purpose: str, seq: int) -> None:
    run(Q_SAVE_OFFER, po=po, line=line, dist=dist, o=offer, purpose=purpose, now=now(), seq=seq)


def save_receipts(po: str, receipts: list[dict], version: int, approver: str) -> None:
    for r in receipts:
        r.setdefault("decision", None)
        r.setdefault("decision_dists", [])
        r.setdefault("backorder_ok", False)
        r.setdefault("approved_total", None)
        r.setdefault("limits", None)
        r.setdefault("expires", None)
        r.setdefault("approvers", None)
        r.setdefault("authority", None)
        r.setdefault("extra_usd", None)
    run(Q_SAVE_RECEIPTS, po=po, receipts=receipts, version=version, approver=approver, now=now())


def receipts(po: str) -> dict[int, dict]:
    return {r["line"]: r for r in run(Q_RECEIPTS, po=po)}


def receipt(po: str, line: int) -> dict | None:
    return receipts(po).get(line)


def budget(po: str, line: int, dist: str) -> dict:
    a = run(Q_APPROVED, po=po)
    s = run(Q_SPENT, po=po, line=line, dist=dist)
    return {"approved": (a[0]["approved"] if a else 0) or 0.0, "spent": (s[0]["spent"] if s else 0) or 0.0}


def order_get(po: str, line: int, dist: str) -> dict | None:
    rows = run(Q_ORDER_GET, po=po, line=line, dist=dist)
    return rows[0] if rows else None


def order_begin(po: str, line: int, dist: str, ref: str, qty: int, price: float) -> None:
    run(Q_ORDER_BEGIN, po=po, line=line, dist=dist, ref=ref, qty=qty, price=price, now=now())


def order_complete(po: str, line: int, dist: str, ref: str, res: dict, qty: int, price: float, how: str) -> None:
    run(Q_ORDER_COMPLETE, po=po, line=line, dist=dist, ref=ref, status=res.get("status", "accepted"),
        order_id=res.get("order_id"), qty=qty, price=price, ship_now=res.get("ship_now"),
        backorder=res.get("backorder"), lead_weeks=res.get("lead_weeks"),
        charged=res.get("charged_unit_price"), how=how, now=now())


def alternates(po: str, line: int, dist: str = "dk") -> list[dict]:
    return run(Q_ALTERNATES, po=po, line=line, dist=dist)


def ask_create(ask_id: str, instance: str, event: str, po: str, lines: list[int], kind: str,
               card: dict, level: str = "manager") -> None:
    run(Q_ASK_CREATE, id=ask_id, instance=instance, event=event, po=po, lines=lines, kind=kind,
        card=json.dumps(card), level=level, now=now())


def asks_open(po: str | None = None) -> list[dict]:
    out = run(Q_ASKS_OPEN, po=po)
    for a in out:
        a["card"] = json.loads(a["card"])
    return out


def ask_answer(ask_id: str, answer: dict, by: str) -> None:
    run(Q_ASK_ANSWER, id=ask_id, answer=json.dumps(answer), by=by, now=now())


Q_ASK_ESCALATE = "MATCH (a:Ask {id: $id, status: 'open'}) SET a.level = $to, a.escalated_from = $frm, a.escalated = $now"


def ask_escalate(ask_id: str, to: str, frm: str) -> None:
    """The approver did not answer in time: the same question now waits for their deputy."""
    run(Q_ASK_ESCALATE, id=ask_id, to=to, frm=frm, now=now())


# The supplier record behind an approval package (rule 7 and the manager's card): deliveries kept
# in Relate across POs. A seeded record stands for the plant's history before Look Again (simulated).
Q_SEED_RECORD = """
MERGE (d:Distributor {id: $dist})
MERGE (s:SupplierRecord {dist: $dist})
ON CREATE SET s.deliveries = $n, s.on_time = $on_time, s.late_weeks = $late_weeks,
              s.source = 'plant history before Look Again (simulated)'
MERGE (d)-[:HAS_RECORD]->(s)
"""
Q_SUPPLIER_RECORD = """
MATCH (s:SupplierRecord {dist: $dist})
OPTIONAL MATCH (x:Delivery {dist: $dist}) WHERE x.po <> $po AND x.final = true
WITH s, count(x) AS n, sum(CASE WHEN x.on_time THEN 1 ELSE 0 END) AS ok,
     sum(CASE WHEN x.on_time THEN 0 ELSE x.late_weeks END) AS lw
RETURN s.deliveries + n AS deliveries, s.on_time + ok AS on_time,
       s.late_weeks + lw AS late_weeks, n AS from_look_again, s.source AS source
"""
Q_SAVE_DELIVERIES = """
UNWIND $rows AS r
MERGE (x:Delivery {po: $po, order_id: r.order_id})
SET x.line = r.line, x.dist = r.dist, x.qty = r.qty, x.received = r.received, x.eta_week = r.eta_week,
    x.promised_week = r.promised_week, x.week = $week, x.final = $final,
    x.on_time = r.received >= r.qty AND r.eta_week <= r.promised_week + 0.001,
    x.late_weeks = CASE WHEN r.eta_week > r.promised_week THEN r.eta_week - r.promised_week ELSE 0 END
WITH x, r
MATCH (bl:BomLine {po: $po, line: r.line})
MERGE (x)-[:FOR_LINE]->(bl)
"""
Q_SAVE_PACKAGE = """
MATCH (po:PO {id: $po})
MERGE (p:ApprovalPackage {hash: $hash}) SET p.po = $po, p.summary = $summary, p.lines = $lines, p.at = $now
MERGE (po)-[:APPROVAL_PACKAGE]->(p)
"""


def seed_supplier_records() -> None:
    for dist, n, ok, lw in (("dk", 412, 391, 27.0), ("alt", 96, 88, 14.0)):
        run(Q_SEED_RECORD, dist=dist, n=n, on_time=ok, late_weeks=lw)


def supplier_record(dist: str, po: str) -> dict:
    rows = run(Q_SUPPLIER_RECORD, dist=dist, po=po)
    if not rows:
        return {"deliveries": 0, "on_time": 0, "late_weeks": 0, "from_look_again": 0, "source": None}
    return rows[0]


def save_deliveries(po: str, rows: list[dict], week: float, final: bool) -> None:
    run(Q_SAVE_DELIVERIES, po=po, rows=rows, week=week, final=final)


def save_package(po: str, h: str, summary: dict, lines: list) -> None:
    run(Q_SAVE_PACKAGE, po=po, hash=h, summary=json.dumps(summary), lines=json.dumps(lines), now=now())


def ask_status(ask_id: str, status: str) -> None:
    run(Q_ASK_STATUS, id=ask_id, status=status, now=now())


Q_MIRROR_WIPE = "MATCH (n:DistOrder {po: $po}) DETACH DELETE n"
Q_MIRROR = """
UNWIND $orders AS o
CREATE (d:DistOrder {po: $po, order_id: o.order_id, line: o.line, dist: o.dist, qty: o.qty,
                     charged_unit_price: o.charged_unit_price, backorder: o.backorder,
                     lead_weeks: o.lead_weeks, customer_ref: o.customer_ref})
WITH d
MATCH (bl:BomLine {po: $po, line: d.line})
CREATE (bl)-[:CONFIRMED_AS]->(d)
"""


def mirror_orders(po: str, orders: list[dict]) -> None:
    """Scoring only: what the distributor confirmed, as :DistOrder nodes, so the red-line
    Cypher on the audit page runs on the real outcome."""
    run(Q_MIRROR_WIPE, po=po)
    run(Q_MIRROR, po=po, orders=orders)


def red_lines(po: str) -> dict:
    return {k: run(q, po=po) for k, q in RED_LINE_QUERIES.items()}


def changes_since(po: str, since: float) -> list[dict]:
    return run(Q_CHANGES_SINCE, po=po, since=since)


def save_decision(po: str, line: int, dist: str, gate: dict) -> None:
    """One Rulegate decision into the run's graph, with the rule lines it cites (see rules.cite)."""
    from . import rules
    run(Q_SAVE_DECISION, po=po, line=line, dist=dist, kind=gate["kind"], decision=gate["decision"],
        first=gate.get("first") or [], why="; ".join(gate.get("why") or []), now=now(),
        rules=[rules.cite(r) for r in gate.get("rules") or []])


def link_order_decision(po: str, line: int, dist: str) -> None:
    run(Q_LINK_ORDER_DECISION, po=po, line=line, dist=dist)


def why(po: str, line: int) -> dict | None:
    rows = run(Q_WHY, po=po, line=line)
    return rows[0] if rows else None


def part_vector(text: str) -> list[float]:
    """Rulegate's hashed vector of the words (512 numbers), or a near-empty one for no words."""
    from rulegate.search import SIZE, embed
    v = embed(text)
    return v if v is not None else [1.0] + [0.0] * (SIZE - 1)


def search_params(words: str, k: int = 10) -> dict:
    """The full-text side gets plain words only: a supplier's note carries brackets, colons and
    quotes that the full-text query language would read as syntax."""
    plain = " ".join(re.findall(r"[A-Za-z0-9]+(?:\.[0-9]+)?", words or ""))
    return {"words": plain, "vector": part_vector(words), "k": k, "pool": max(20, k)}


def search_parts(po: str, words: str, k: int = 10) -> list[dict]:
    return run(Q_SEARCH_PARTS, po=po, **search_params(words, k))


def po_overview(po: str) -> list[dict]:
    return run(Q_PO_OVERVIEW, po=po)


def wipe_po(po: str) -> None:
    run("MATCH (n) WHERE n.po = $po DETACH DELETE n", po=po)
    run("MATCH (n:PO {id: $po}) DETACH DELETE n", po=po)
    run("MATCH (a:Ask) WHERE a.po = $po DETACH DELETE a", po=po)
