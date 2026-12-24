"""The activity that reads the supplier's acknowledgements: collect them (pub/sub, or asked for),
put them in order, find the line and the price of the ones that only say it in words, and compare
each confirmed price with its approval."""

from __future__ import annotations

import json
import queue
import re
import threading
import time
import uuid
from collections.abc import Mapping
from typing import TYPE_CHECKING, Protocol, cast

from . import activities_base as base
from . import config, graph, memory, model, rules, supplier, trace
from .log import error_code, log
from .open_answers import NOT_READ, doubt, left_open, prices
from .records import Receipt

if TYPE_CHECKING:
    from dapr.clients import DaprClient


NO_PRICE = "no confirmed USD price"
ACK_EPS = 1e-9  # a confirmed price this close to the limit is at it


def reconcile(ctx: object, inp: dict) -> dict:
    """Read acknowledgements once, then repair what came back: sort by line, drop
    duplicates by (line, order id), read irregular notes with the model, compare the
    acknowledged price with the receipt (flag for the manager, never change the order)."""
    run_id, inst = base.ctxinfo(inp)
    raw, how = _acks_by_pubsub(inp)
    if raw is None:
        r = supplier.call(inp, "GET", "/acks", params={"po": inp["po"]}, line=None, name="read_acks")
        raw, how = supplier.answer(r, supplier.AcksAnswer)["acks"], "asked"
    t = time.monotonic()
    for a in raw:
        if a.get("line") is None:  # the supplier named the part, not the line: find the line in the run's memory
            a["line"], a["matched_by"] = _line_for(inp, a)
    acks, dupes, unmatched, disorder = sort_acks(raw)
    trace.emit(
        run_id,
        inst,
        "repair",
        "sort_dedupe_acks",
        reason="REPAIR" if (dupes or disorder) else None,
        ms=(time.monotonic() - t) * 1000,
        tool_calls=0,
        tokens=0,
        out_of_order=disorder,
        duplicates=dupes,
        acks=len(raw),
        arrived_by=how,
    )
    for a in acks:
        if a["unit_price"] is None and a.get("note"):
            _read_note(inp, a)
        if to_ask(a):
            _read_open(inp, a)
    with trace.span(run_id, inst, "relate", "receipts"):
        rc = graph.receipts(inp["po"])
    return {
        "acks": len(acks),
        "duplicates_dropped": dupes,
        "out_of_order": disorder,
        "flags": [
            *map(_no_line_flag, unmatched),
            *(f for a in acks if (f := ack_flag(a, cast("Receipt | None", rc.get(a["line"]))))),
        ],
        "boot": trace.BOOT,
        "arrived_by": how,
    }


def sort_acks(raw: list[dict]) -> tuple[list[dict], int, list[dict], int]:
    """(one ack per line and order, sorted; duplicates dropped; acks with no line; how many came out of order)."""
    seen: set[tuple] = set()
    acks, dupes, unmatched = [], 0, []
    for a in raw:
        if a.get("line") is None:  # no line found for it: a person looks
            unmatched.append(a)
            continue
        key = (a["line"], a["order_id"])
        if key in seen:
            dupes += 1
            continue
        seen.add(key)
        acks.append(a)
    disorder = sum(1 for before, after in zip(acks, acks[1:]) if after["line"] < before["line"])
    acks.sort(key=lambda a: (a["line"], a["order_id"]))
    return acks, dupes, unmatched, disorder


def _read_note(inp: dict, a: dict) -> None:
    """The acknowledgement reader's task: the price one note confirms, checked against its own words."""
    run_id, inst = base.ctxinfo(inp)
    answer, usage = base.ask_model(
        inp, "read_ack", lambda: model.read_ack(a["note"], a.get("qty"), a["line"]), line=a["line"]
    )
    repair = take_reading(a, answer.get("unit_price"), bool(usage.get("fallback")))
    if repair:
        facts = {"price": a["unit_price"], "read": answer.get("unit_price")}
        trace.emit(run_id, inst, "repair", repair, line=a["line"], reason="REPAIR", **facts)


def take_reading(a: dict, read: float | None, failed: bool) -> str | None:
    """Put the price of a note into its acknowledgement; returns the repair made. When the model read the note and
    found no confirmed price, code may still find one to compare, but it does not make the note a confirmation."""
    a["unit_price"], a["guessed"], repair = ack_price(a["note"], read, failed)
    a["none_read"], a["failed"] = read is None and not failed, failed
    return repair


def to_ask(a: Mapping) -> bool:
    """Is the model asked what this note leaves open? Only for a price it read as confirmed itself, and only when the
    words do not send the note to the manager anyway."""
    if not a.get("note") or a["unit_price"] is None or a.get("none_read") or a.get("failed"):
        return False
    found = doubt(a["note"], a["unit_price"], a.get("qty"))
    return not (found and found.sure)


def _read_open(inp: dict, a: dict) -> None:
    """The question reader's task. What it says counts only as far as code can check it (open_answers.left_open)."""
    run_id, inst = base.ctxinfo(inp)
    answer, usage = base.ask_model(
        inp, "read_open", lambda: model.read_open(a["note"], a.get("qty"), a["line"]), line=a["line"]
    )
    take_points(a, answer, usage)
    trace.emit(run_id, inst, "step", "read_open", line=a["line"], open=still_open(a), **answer)


def take_points(a: dict, answer: Mapping, usage: Mapping) -> None:
    """Keep the answer, or that a model was asked and gave none that passed its check. With no model set at all
    (the stand-in) only the words count."""
    if usage.get("fallback") is False:
        a["points"] = answer
    elif usage.get("fallback"):
        a["failed"] = True


def still_open(a: Mapping) -> str | None:
    """Why this acknowledgement confirms no price yet, or None."""
    found = doubt(a.get("note"), a["unit_price"], a.get("qty"))
    if found and found.sure:
        return found.why
    if a["unit_price"] is None:
        return found.why if found else NO_PRICE
    if a.get("failed"):
        return NOT_READ
    if (points := a.get("points")) is not None:
        return left_open(a["note"], points, a["unit_price"], a.get("qty"))
    return found.why if found else None


def _no_line_flag(a: Mapping) -> dict:
    return {
        "line": None,
        "order_id": a.get("order_id"),
        "ack": a.get("unit_price"),
        "approved": None,
        "why": "no PO line found for this acknowledgement",
    }


def ack_flag(a: Mapping, rc: Receipt | None) -> dict | None:
    """What the manager should know about one acknowledgement, or None when it agrees with the approval. A flag with
    `open` gets a card of its own: the note confirms no one price, so there is nothing to check the bill against."""
    if not rc:
        return None
    flag = {"line": a["line"], "ack": a["unit_price"], "approved": rc["unit_price"]}
    why = still_open(a)
    above = (
        a["unit_price"] is not None and rules.above_variance(a["unit_price"], rc, ACK_EPS) and not rc.get("decision")
    )
    if why and not (why == NOT_READ and above):  # whatever price was read in it
        return {**flag, "why": why, "open": prices(a.get("note") or "")}
    if above:  # as the plain rule reads it, too: the manager gets the card, which names the price
        return {**flag, "why": "above the approval", **({"read_by": "plain rule"} if a.get("guessed") else {})}
    if a.get("none_read"):
        return {**flag, "why": NO_PRICE, "open": prices(a.get("note") or "")}
    if a.get("guessed"):
        return {**flag, "why": "price read by the plain rule after the model's answer failed its check"}
    return None


_AMOUNT = r"(\d{1,3}(?:[ ,]\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*"
_USD_PRICE = r"USD\s*" + _AMOUNT
# "USD 0.1944 per unit": a price the note states per piece, in so many words
_PER_PIECE = re.compile(_USD_PRICE + r"(?:per|/|a|each)\s*(?:unit|piece|pc|pcs)\b", re.I)
# "USD 11 each", "US$ 11/ea", also stated per piece, but not "each 100", "each box" or "each set of 4". People write it in
# offers and old prices too, so it only ever raises a reading; it never fills one in.
_EACH = re.compile(
    r"(?<![A-Z])US(?:D|\s?\$)\s*"
    + _AMOUNT
    + r"[/(]?\s*(?:each|ea)\b(?!\s*(?:\d|(?:box|bag|pack|package|packet|carton|case|reel|roll|set|kit|pair|dozen|"
    r"tray|tube|lot|bundle|hundred|thousand)\b))",
    re.I,
)


def _prices(pattern: re.Pattern[str], note: str) -> list[float]:
    return [float(re.sub(r"[ ,]", "", m.group(1))) for m in pattern.finditer(note or "")]


def ack_price(note: str, read: float | None, failed: bool) -> tuple[float | None, bool, str | None]:
    """The price an acknowledgement is checked at: (price, read by the plain rule, the repair made).
    The model's reading of a note is a reading of the supplier's free text, never a confirmed value on
    its own: when the note states a price per piece in so many words (USD 0.1944 per unit, USD 11 each)
    higher than the reading, the highest such price is checked, so a line is never cleared below what the
    supplier's own words state. With no reading, a price stated per unit or piece is taken."""
    stated = _prices(_PER_PIECE, note)
    if read is None:
        return (stated[0], True, "ack_price_per_piece") if stated else (None, failed, None)
    highest = max([*stated, *_prices(_EACH, note)], default=0.0)
    if highest > read * (1 + 1e-6) + 1e-9:
        return highest, True, "ack_price_stated_higher"
    return read, failed, None


def _line_for(inp: dict, a: dict) -> tuple[int | None, list | None]:
    """The PO line an acknowledgement is about when it names only the part: Relate's full-text and
    vector search over this PO's parts list, fused in one statement (cypher.Q_SEARCH_PARTS), read
    through the read-only MCP server. The line is taken only when one hit clearly leads; else no
    line, and the ack goes to a person."""
    run_id, inst = base.ctxinfo(inp)
    note = a.get("note") or ""
    with trace.span(run_id, inst, "relate", "match_ack_line", order_id=a.get("order_id")) as h:
        try:
            with trace.for_instance(inst, inp.get("po")):
                hits = memory.shared().search(inp["po"], note, 3)
            h["via"] = "mcp"
        except Exception as e:  # noqa: BLE001  the MCP server is optional: ask Relate directly
            log("memory_search_direct", "warning", run=run_id, instance=inst, code=error_code(e))
            hits = graph.search_parts(inp["po"], note, 3)
            h["via"] = f"bolt:{type(e).__name__}"
        best = hits[0] if hits else None
        clear = best and set(best["found_by"]) == {"vector", "words"}
        if not (clear and (len(hits) == 1 or hits[0]["score"] > hits[1]["score"])):
            best = None
        h.update(
            line=best["line"] if best else None,
            found_by=best["found_by"] if best else None,
            hits=[[x["line"], x["score"]] for x in hits],
        )
    return (best["line"], best["found_by"]) if best else (None, None)


# --- through Dapr pub/sub ------------------------------------------------------------------------

ACK_TOPIC = "acks"
ACK_WAIT_S = 20.0  # simulated seconds to wait for the messages of one sending
ACK_WAIT_EACH_S = 0.4  # and at least this long for each: a remote broker takes about 0.2 s a message
ACK_WAIT_MOST_S = 600.0  # hard limit while old messages are still draining


class _Message(Protocol):
    def data(self) -> object: ...


class _Subscription(Protocol):
    def next_message(self) -> _Message | None: ...
    def respond_success(self, message: _Message) -> None: ...
    def close(self) -> None: ...


class _Inbox:
    """One subscription, read by a thread of its own: next_message() blocks with no timeout."""

    def __init__(self, sub: _Subscription) -> None:
        self.sub, self.seen = sub, 0
        self._queue: queue.Queue[_Message] = queue.Queue()
        self._done = threading.Event()
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        while not self._done.is_set():
            try:
                m = self.sub.next_message()
            except Exception as e:  # noqa: BLE001  the stream is closed: normal at the end
                if not self._done.is_set():
                    log("ack_stream_closed", "warning", code=error_code(e))
                return
            if m is not None:
                self._queue.put(m)

    def collect(self, po: str, nonce: str, n: int) -> dict[int, dict]:
        """The sending's messages by number. Every message is confirmed to the broker as it is read;
        one left from an earlier sending is dropped, and makes the wait longer."""
        start = time.monotonic()
        # network time does not shrink with the time scale, so wait for the count, not only the scaled time
        until, got = start + max(config.scaled(ACK_WAIT_S), ACK_WAIT_EACH_S * n), {}
        while len(got) < n and time.monotonic() < until:
            try:
                m = self._queue.get(timeout=max(0.05, until - time.monotonic()))
            except queue.Empty:
                break
            self.seen += 1
            body = _body(m)
            if body.get("po") == po and body.get("nonce") == nonce and body.get("n") == n:
                got[body["seq"]] = body["ack"]
            else:
                until = min(max(until, time.monotonic() + config.scaled(ACK_WAIT_S)), start + ACK_WAIT_MOST_S)
            self.sub.respond_success(m)
        return got

    def close(self) -> None:
        self._done.set()
        _close(self.sub)


def _body(m: _Message) -> dict:
    """The message's JSON object, or {} for anything else on the topic."""
    data = m.data()
    if isinstance(data, (str, bytes)):
        try:
            data = json.loads(data)
        except ValueError:
            return {}
    return data if isinstance(data, dict) else {}


def _close(x: _Subscription | DaprClient) -> None:
    try:
        x.close()
    except Exception as e:  # noqa: BLE001  it is being thrown away either way
        log("pubsub_close_failed", "warning", code=error_code(e))


def _acks_by_pubsub(inp: dict) -> tuple[list | None, str]:
    """The acknowledgements through Dapr pub/sub, on one topic, `acks` (Catalyst's managed broker
    allows ten topics, so not one per PO or per sending): subscribe first, then ask the supplier to
    send; each sending has its own id, and only messages with this PO and this id are kept. Missing
    ones after the wait: ask for a new sending, once. Returns (None, "asked") when pub/sub is not
    there or the messages did not all come, and the caller asks the supplier instead."""
    run_id, inst = base.ctxinfo(inp)
    try:
        from dapr.clients import DaprClient  # lazy: opens a connection to the sidecar, which tests do not have

        client = DaprClient()
    except Exception as e:  # noqa: BLE001  pub/sub is optional
        trace.emit(run_id, inst, "tool", "subscribe_acks", status="unavailable", why=error_code(e))
        return None, "asked"
    t = time.monotonic()
    try:
        for attempt in (1, 2):
            try:
                sub = client.subscribe(pubsub_name="pubsub", topic=ACK_TOPIC)
            except Exception as e:  # noqa: BLE001
                trace.emit(run_id, inst, "tool", "subscribe_acks", status="unavailable", why=error_code(e))
                return None, "asked"
            inbox = _Inbox(sub)
            try:
                got, n = _one_sending(inp, inbox)
            finally:
                inbox.close()
            if got is None:
                return None, "asked"
            if len(got) == n:
                if n:
                    trace.emit(
                        run_id,
                        inst,
                        "tool",
                        "subscribe_acks",
                        status="200",
                        ms=(time.monotonic() - t) * 1000,
                        acks=n,
                        topic=ACK_TOPIC,
                        attempt=attempt,
                    )
                return [got[k] for k in range(n)], "pubsub"
            trace.emit(
                run_id, inst, "retry", "publish_acks", reason="MISSING_ACKS", got=len(got), of=n, seen=inbox.seen
            )
        trace.emit(run_id, inst, "tool", "subscribe_acks", status="incomplete")
        return None, "asked"
    finally:
        _close(client)


def _one_sending(inp: dict, inbox: _Inbox) -> tuple[dict[int, dict] | None, int]:
    """Ask the supplier to send, and collect what comes: (messages by number, how many it sent). None
    when the supplier cannot publish."""
    run_id, inst = base.ctxinfo(inp)
    nonce = uuid.uuid4().hex[:12]
    params = {"po": inp["po"], "nonce": nonce}
    pub = supplier.call(inp, "POST", "/acks/publish", params=params, line=None, name="publish_acks").json()
    if pub.get("of") == 0:
        return {}, 0
    if not pub.get("published"):
        trace.emit(run_id, inst, "tool", "publish_acks", status="not_sent", why=pub.get("why"))
        return None, 0
    return inbox.collect(inp["po"], nonce, pub["of"]), pub["of"]
