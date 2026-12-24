"""Every Cypher statement the app runs on Relate. graph.py has the functions that run them; the audit
page quotes them as they are here."""

from __future__ import annotations

SETUP = [
    "CREATE CONSTRAINT po_id IF NOT EXISTS FOR (p:PO) REQUIRE p.id IS UNIQUE",
    "CREATE CONSTRAINT part_mpn IF NOT EXISTS FOR (p:Part) REQUIRE p.mpn IS UNIQUE",
    "CREATE CONSTRAINT dist_id IF NOT EXISTS FOR (d:Distributor) REQUIRE d.id IS UNIQUE",
    "CREATE INDEX bomline_key IF NOT EXISTS FOR (b:BomLine) ON (b.po, b.line)",
    "CREATE INDEX order_key IF NOT EXISTS FOR (o:Order) ON (o.po, o.line, o.dist)",
    "CREATE INDEX ask_status IF NOT EXISTS FOR (a:Ask) ON (a.status)",
    "CREATE INDEX offer_key IF NOT EXISTS FOR (o:Offer) ON (o.po, o.line, o.dist)",
    "CREATE INDEX receipt_key IF NOT EXISTS FOR (r:Receipt) ON (r.po, r.line)",
    "CREATE INDEX ask_id IF NOT EXISTS FOR (a:Ask) ON (a.id)",
    "CREATE INDEX ask_po IF NOT EXISTS FOR (a:Ask) ON (a.po)",
    "CREATE INDEX decision_key IF NOT EXISTS FOR (d:Decision) ON (d.po, d.line, d.dist)",
    "CREATE INDEX confirmed_po IF NOT EXISTS FOR (o:DistOrder) ON (o.po)",
    "CREATE INDEX delivery_key IF NOT EXISTS FOR (d:Delivery) ON (d.po, d.order_id)",
    "CREATE INDEX refdes_key IF NOT EXISTS FOR (r:RefDes) ON (r.po, r.ref)",
    "CREATE INDEX package_hash IF NOT EXISTS FOR (p:ApprovalPackage) ON (p.hash)",
    "CREATE INDEX supplier_record IF NOT EXISTS FOR (s:SupplierRecord) ON (s.dist)",
    "CREATE FULLTEXT INDEX part_text IF NOT EXISTS FOR (p:Part) ON EACH [p.description, p.kind, p.manufacturer, p.mpn]",
    "CREATE VECTOR INDEX part_vector IF NOT EXISTS FOR (p:Part) ON (p.vector) "
    "OPTIONS {indexConfig: {`vector.dimensions`: 512, `vector.similarity_function`: 'cosine'}}",
]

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
                    authority: r.authority, extra_usd: r.extra_usd, dist: r.dist, need: r.need})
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
       rc.extra_usd AS extra_usd, rc.dist AS dist, rc.need AS need
ORDER BY line
"""

# Relate query (before every order): the newest receipt of one line.
Q_RECEIPT = Q_RECEIPTS.replace("MATCH (rc:Receipt {po: $po})", "MATCH (rc:Receipt {po: $po, line: $line})")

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
       a.kind AS kind, a.card AS card, a.created AS created, a.level AS level,
       a.escalated AS escalated, a.shown_at AS shown
ORDER BY a.created
"""

Q_ASK_OPEN = """
MATCH (a:Ask {id: $id, status: 'open'})
RETURN a.id AS id, a.instance AS instance, a.event AS event, a.po AS po, a.lines AS lines,
       a.kind AS kind, a.card AS card, a.created AS created, a.level AS level,
       a.escalated AS escalated, a.shown_at AS shown
"""

# When a person first saw the question; later views keep the first time.
Q_ASK_SHOWN = """
MATCH (a:Ask {id: $id}) SET a.shown_at = coalesce(a.shown_at, $now) RETURN a.shown_at AS shown
"""

Q_ASK_ANSWER = """
MATCH (a:Ask {id: $id, status: 'open'}) SET a.status = 'answered', a.answer = $answer, a.answered = $now, a.by = $by
"""

Q_ASK_STATUS = "MATCH (a:Ask {id: $id}) SET a.status = $status, a.updated = $now"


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

Q_ASK_ESCALATE = (
    "MATCH (a:Ask {id: $id, status: 'open'}) SET a.level = $to, a.escalated_from = $frm, a.escalated = $now"
)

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
MERGE (p:ApprovalPackage {hash: $hash, po: $po}) SET p.summary = $summary, p.lines = $lines, p.at = $now
MERGE (po)-[:APPROVAL_PACKAGE]->(p)
"""

# The lines a signature is about: of the package its card names, or of the PO's newest one when it names none.
Q_PACKAGE_LINES = """
MATCH (p:ApprovalPackage {po: $po}) WHERE $hash = '' OR p.hash = $hash
RETURN p.lines AS lines ORDER BY p.at DESC LIMIT 1
"""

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

# Everything one PO left behind, by kind of node (each kind has an index on its PO), a batch at a time.
PO_LABELS = (
    *("Offer", "Receipt", "Order", "RefDes", "Ask", "Decision", "DistOrder", "Delivery"),
    *("ApprovalPackage", "BomLine"),
)
WIPE_BATCH = 2000
Q_WIPE_LABEL = "MATCH (n:%s {po: $po}) WITH n LIMIT $batch DETACH DELETE n RETURN count(*) AS n"
Q_WIPE_PO = "MATCH (n:PO {id: $po}) DETACH DELETE n"
