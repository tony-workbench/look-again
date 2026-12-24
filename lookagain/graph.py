"""Relate by Neo4j: the run's memory.

Everything the workflow needs after a restart lives here as a graph:
Bike, PO, BomLine, Part, Distributor, Offer, Receipt, Approver, Order, RefDes, Ask.
Relate (relatedb.ai) serves it over Bolt (scripts/stack.sh); NEO4J_URI / NEO4J_USERNAME /
NEO4J_PASSWORD point the same code at any other Bolt server. The statements are in cypher.py;
the audit page quotes them.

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
from collections.abc import Mapping, Sequence
from typing import Any, LiteralString, cast

from neo4j import Driver, GraphDatabase
from rulegate.search import SIZE, embed

from . import config, cypher, rules
from .cypher import (
    Q_ALTERNATES,
    Q_CHANGES_SINCE,
    Q_ORDER_COMPLETE,
    Q_ORDER_GET,
    Q_QUANTITIES,
    Q_RECEIPTS,
    Q_SEARCH_PARTS,
    Q_WHY,
    RED_LINE_QUERIES,
)
from .records import Budget, Decision, DeliveryRecord, LineNo, RunId

Row = dict[str, Any]  # one result row: its fields are the RETURN of its statement

_driver: Driver | None = None


def driver() -> Driver:
    global _driver
    if _driver is None:
        auth = (config.NEO4J_USER, config.NEO4J_PASSWORD) if config.NEO4J_USER else None
        _driver = GraphDatabase.driver(config.NEO4J_URI, auth=auth, notifications_min_severity="OFF")
    return _driver


def run(statement: str, **params: object) -> list[Row]:
    """One statement from cypher.py; values only ever go in as parameters."""
    with driver().session(database=config.NEO4J_DATABASE) as s:
        return [r.data() for r in s.run(cast(LiteralString, statement), params)]


def setup() -> None:
    for c in cypher.SETUP:
        run(c)
    seed_supplier_records()


def now() -> float:
    return time.time()


def _words(line: Mapping) -> str:
    return " ".join(str(line.get(k) or "") for k in ("description", "kind", "manufacturer", "mpn"))


def save_bom(po: str, run_id: RunId, mode: str, lines: Sequence[Mapping]) -> None:
    rows = [{**x, "vector": part_vector(_words(x))} for x in lines]
    run(cypher.Q_SAVE_BOM, po=po, bikes=config.BIKES, run=run_id, mode=mode, now=now(), lines=rows)


def quantities(po: str) -> list[Row]:
    return run(Q_QUANTITIES, po=po)


def save_offer(po: str, line: LineNo, dist: str, offer: Mapping, purpose: str, seq: int) -> None:
    run(cypher.Q_SAVE_OFFER, po=po, line=line, dist=dist, o=offer, purpose=purpose, now=now(), seq=seq)


# A receipt's fields that may be missing: a property that is not given must still be a parameter.
_RECEIPT_EMPTY = {
    "decision": None,
    "decision_dists": [],
    "backorder_ok": False,
    **dict.fromkeys(("approved_total", "limits", "expires", "approvers", "authority", "extra_usd", "dist", "need")),
}


def save_receipts(po: str, receipts: Sequence[Mapping], version: int, approver: str) -> None:
    rows = [{**_RECEIPT_EMPTY, **r} for r in receipts]
    run(cypher.Q_SAVE_RECEIPTS, po=po, receipts=rows, version=version, approver=approver, now=now())


def receipts(po: str) -> dict[LineNo, Row]:
    return {r["line"]: r for r in run(Q_RECEIPTS, po=po)}


def receipt(po: str, line: LineNo) -> Row | None:
    rows = run(cypher.Q_RECEIPT, po=po, line=line)
    return rows[0] if rows else None


def budget(po: str, line: LineNo, dist: str) -> Budget:
    a = run(cypher.Q_APPROVED, po=po)
    s = run(cypher.Q_SPENT, po=po, line=line, dist=dist)
    return {"approved": (a[0]["approved"] if a else 0) or 0.0, "spent": (s[0]["spent"] if s else 0) or 0.0}


def order_get(po: str, line: LineNo, dist: str) -> Row | None:
    rows = run(Q_ORDER_GET, po=po, line=line, dist=dist)
    return rows[0] if rows else None


def order_begin(po: str, line: LineNo, dist: str, ref: str, qty: int, price: float) -> None:
    run(cypher.Q_ORDER_BEGIN, po=po, line=line, dist=dist, ref=ref, qty=qty, price=price, now=now())


def order_complete(po: str, line: LineNo, dist: str, ref: str, res: Mapping, qty: int, price: float, how: str) -> None:
    run(
        Q_ORDER_COMPLETE,
        po=po,
        line=line,
        dist=dist,
        ref=ref,
        status=res.get("status", "accepted"),
        order_id=res.get("order_id"),
        qty=qty,
        price=price,
        ship_now=res.get("ship_now"),
        backorder=res.get("backorder"),
        lead_weeks=res.get("lead_weeks"),
        charged=res.get("charged_unit_price"),
        how=how,
        now=now(),
    )


def alternates(po: str, line: LineNo, dist: str = "dk") -> list[Row]:
    return run(Q_ALTERNATES, po=po, line=line, dist=dist)


# --- questions to a person -------------------------------------------------------------------


def ask_create(
    ask_id: str, instance: str, event: str, po: str, lines: list[int], kind: str, card: Mapping, level: str = "manager"
) -> None:
    run(
        cypher.Q_ASK_CREATE,
        id=ask_id,
        instance=instance,
        event=event,
        po=po,
        lines=lines,
        kind=kind,
        card=json.dumps(card),
        level=level,
        now=now(),
    )


def _ask(row: Row) -> Row:
    return {**row, "card": json.loads(row["card"])}


def asks_open(po: str | None = None) -> list[Row]:
    return [_ask(a) for a in run(cypher.Q_ASKS_OPEN, po=po)]


def ask_open(ask_id: str) -> Row | None:
    """One question that still waits for its answer, or None."""
    rows = run(cypher.Q_ASK_OPEN, id=ask_id)
    return _ask(rows[0]) if rows else None


def ask_shown(ask_id: str) -> float | None:
    """A person looked at the question: keeps, and returns, the first time that happened."""
    rows = run(cypher.Q_ASK_SHOWN, id=ask_id, now=now())
    return rows[0]["shown"] if rows else None


def ask_answer(ask_id: str, answer: Mapping, by: str) -> None:
    run(cypher.Q_ASK_ANSWER, id=ask_id, answer=json.dumps(answer), by=by, now=now())


def ask_escalate(ask_id: str, to: str, frm: str) -> None:
    """The approver did not answer in time: the same question now waits for their deputy."""
    run(cypher.Q_ASK_ESCALATE, id=ask_id, to=to, frm=frm, now=now())


def ask_status(ask_id: str, status: str) -> None:
    run(cypher.Q_ASK_STATUS, id=ask_id, status=status, now=now())


# --- suppliers, deliveries and the approval package ------------------------------------------

# Each supplier's deliveries before Look Again (simulated): deliveries, on time, weeks late in all.
SEED_RECORDS = {"dk": (412, 391, 27.0), "alt": (96, 88, 14.0)}


def seed_supplier_records() -> None:
    for dist, (n, on_time, late_weeks) in SEED_RECORDS.items():
        run(cypher.Q_SEED_RECORD, dist=dist, n=n, on_time=on_time, late_weeks=late_weeks)


def supplier_record(dist: str, po: str) -> DeliveryRecord:
    rows = run(cypher.Q_SUPPLIER_RECORD, dist=dist, po=po)
    r = rows[0] if rows else {}
    return {
        "deliveries": r.get("deliveries", 0),
        "on_time": r.get("on_time", 0),
        "late_weeks": r.get("late_weeks", 0),
        "from_look_again": r.get("from_look_again", 0),
        "source": r.get("source"),
    }


def save_deliveries(po: str, rows: Sequence[Mapping], week: float, final: bool) -> None:
    run(cypher.Q_SAVE_DELIVERIES, po=po, rows=rows, week=week, final=final)


def save_package(po: str, h: str, summary: Mapping, lines: Sequence[Mapping]) -> None:
    run(cypher.Q_SAVE_PACKAGE, po=po, hash=h, summary=json.dumps(summary), lines=json.dumps(lines), now=now())


def package_lines(po: str, h: str | None = None) -> list[dict] | None:
    """Every line of the package `h` of this PO (its newest one without `h`), or None when none is saved."""
    rows = run(cypher.Q_PACKAGE_LINES, po=po, hash=h or "")
    return json.loads(rows[0]["lines"]) if rows else None


def mirror_orders(po: str, orders: Sequence[Mapping]) -> None:
    """Scoring only: what the distributor confirmed, as :DistOrder nodes, so the red-line
    Cypher on the audit page runs on the real outcome."""
    run(cypher.Q_MIRROR_WIPE, po=po)
    run(cypher.Q_MIRROR, po=po, orders=orders)


def red_lines(po: str) -> dict[str, list[Row]]:
    return {k: run(q, po=po) for k, q in RED_LINE_QUERIES.items()}


# --- why a line was handled as it was, and search --------------------------------------------


def changes_since(po: str, since: float) -> list[Row]:
    return run(Q_CHANGES_SINCE, po=po, since=since)


def save_decision(po: str, line: LineNo, dist: str, gate: Decision) -> None:
    """One Rulegate decision into the run's graph, with the rule lines it cites (see rules.cite)."""
    run(
        cypher.Q_SAVE_DECISION,
        po=po,
        line=line,
        dist=dist,
        kind=gate["kind"],
        decision=gate["decision"],
        first=gate.get("first") or [],
        why="; ".join(gate.get("why") or []),
        now=now(),
        rules=[rules.cite(r) for r in gate.get("rules") or []],
    )


def link_order_decision(po: str, line: LineNo, dist: str) -> None:
    run(cypher.Q_LINK_ORDER_DECISION, po=po, line=line, dist=dist)


def why(po: str, line: LineNo) -> Row | None:
    rows = run(Q_WHY, po=po, line=line)
    return rows[0] if rows else None


def part_vector(text: str) -> list[float]:
    """Rulegate's hashed vector of the words (512 numbers), or a near-empty one for no words."""
    v = embed(text)
    return v if v is not None else [1.0] + [0.0] * (SIZE - 1)


def search_params(words: str, k: int = 10) -> Row:
    """The full-text side gets plain words only: a supplier's note carries brackets, colons and
    quotes that the full-text query language would read as syntax."""
    plain = " ".join(re.findall(r"[A-Za-z0-9]+(?:\.[0-9]+)?", words or ""))
    return {"words": plain, "vector": part_vector(words), "k": k, "pool": max(20, k)}


def search_parts(po: str, words: str, k: int = 10) -> list[Row]:
    return run(Q_SEARCH_PARTS, po=po, **search_params(words, k))


def wipe_po(po: str) -> None:
    """Everything of one PO; the parts, the suppliers and other POs stay."""
    for label in cypher.PO_LABELS:
        while run(cypher.Q_WIPE_LABEL % label, po=po, batch=cypher.WIPE_BATCH)[0]["n"] >= cypher.WIPE_BATCH:
            pass
    run(cypher.Q_WIPE_PO, po=po)
