"""Calls to the supplier: one place for the client, the retries, the waits and the trace of each try.

One call, with everything it repeats and waits for, ends after config.SUPPLIER_CALL_LIMIT_S (scaled),
or when the run's own time is up. Time held by Stop before a try is not counted. Waits grow, and each
gets up to a second (scaled) of chance, so parallel reads that failed together do not all come back together.

What the supplier answers is checked against its contract here (the *Answer classes): an answer
that does not fit is an error that names the field, not a KeyError somewhere later.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from typing import TypeVar

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError

from . import activities_base as base
from . import config, run_clock, safety, trace
from .log import log

_http: httpx.Client | None = None


def http() -> httpx.Client:
    global _http
    if _http is None:
        _http = httpx.Client(base_url=config.DIST_URL, timeout=config.scaled(config.CLIENT_TIMEOUT_S))
    return _http


# --- what the supplier's answers must hold ---------------------------------------------------


class _Answer(BaseModel):
    """The fields this side reads. More fields are fine, so the supplier can add one."""

    model_config = ConfigDict(extra="allow")


class OfferAnswer(_Answer):
    dist: str
    unit_price: float
    stock: int
    lead_weeks: float
    packaging: str
    moq: int
    status: str
    fingerprint: str


class OrderAnswer(_Answer):
    order_id: int
    status: str
    backorder: int
    charged_unit_price: float


class LookupAnswer(_Answer):
    class Row(_Answer):
        order_id: int | None = None
        status: str

    orders: list[Row]


class Shipment(_Answer):
    week: float
    qty: int


class DeliveriesAnswer(_Answer):
    class Row(_Answer):
        order_id: int
        dist: str
        line: int
        qty: int
        received: int
        eta_week: float  # when the last piece comes
        shipments: list[Shipment] | None = None  # what comes when; without it, all of it in eta_week
        promised_week: float
        week_now: float
        expedites: int
        unit_price: float
        slipped: bool

    orders: list[Row]


class ExpediteAnswer(_Answer):
    charged_usd: float


class AcksAnswer(_Answer):
    class Row(_Answer):
        line: int | None
        order_id: int
        unit_price: float | None
        note: str | None = None

    acks: list[Row]


class BadAnswer(RuntimeError):
    """The supplier answered with something its contract does not allow."""


class NotSent(RuntimeError):
    """A write that was not sent: the run ends before the supplier could have answered it."""


A = TypeVar("A", bound=_Answer)


def answer(r: httpx.Response, shape: type[A]) -> dict:
    """The answer's JSON, once it fits its contract."""
    try:
        body = r.json()
        shape.model_validate(body)
    except ValidationError as e:
        where = ".".join(str(x) for x in e.errors()[0]["loc"])
        raise BadAnswer(f"{shape.__name__}: field {where or 'body'} is missing or of the wrong kind") from None
    except ValueError:
        raise BadAnswer(f"{shape.__name__}: not JSON") from None
    return body


# --- one call, with its retries --------------------------------------------------------------


def _retry_after(r: httpx.Response) -> float:
    """Retry-After in seconds; 0 when missing or given as an HTTP date."""
    try:
        return max(float(r.headers.get("Retry-After", "0") or 0), 0.0)
    except ValueError:
        return 0.0


def jitter() -> float:
    return random.uniform(0, 1)


def _spread(seconds: float) -> float:
    return seconds + config.scaled(jitter())


class _Try:
    """One supplier call: its tries so far, and the time it has left."""

    def __init__(self, inp: dict, name: str, line: int | None, write: bool) -> None:
        self.run, self.inst = base.ctxinfo(inp)
        self.guard, self.name, self.line = bool(inp.get("guard")), name, line
        # What may land without an answer is only sent with the whole client timeout left to hear one.
        self.needs = config.scaled(config.CLIENT_TIMEOUT_S) if write else 0.0
        limit = run_clock.clamp(
            self.run, max(config.scaled(config.SUPPLIER_CALL_LIMIT_S), config.SUPPLIER_CALL_LEAST_S)
        )
        self.until = time.monotonic() + limit
        self.timeouts = self.unavailable = 0
        self.began = time.monotonic()

    def left(self) -> float:
        return self.until - time.monotonic()

    def ask_first(self, before_try: Callable[[], None]) -> None:
        """before_try, whose time does not count: Stop may hold it for hours. The run's own limit still does."""
        t = time.monotonic()
        before_try()
        now = time.monotonic()
        self.until = now + run_clock.clamp(self.run, self.until + (now - t) - now)

    def start(self) -> None:
        """Before each try. A write needs the whole client timeout, also the first one and one that Stop held."""
        self.began = time.monotonic()
        if self.needs and self.left() < self.needs:
            self.tool("not_sent")
            what = self.name if self.line is None else f"{self.name}, line {self.line}"
            raise NotSent(f"{what}: not sent, too little time is left to hear the answer")

    def timeout(self) -> float | None:
        """What this try gets when less than the client's own timeout is left, else None. A write gets it whole."""
        if self.needs:
            return None
        return max(self.left(), 0.01) if self.left() < config.scaled(config.CLIENT_TIMEOUT_S) else None

    def tool(self, status: str, *, reason: str | None = None, **more: object) -> None:
        ms = (time.monotonic() - self.began) * 1000
        trace.emit(self.run, self.inst, "tool", self.name, line=self.line, ms=ms, status=status, reason=reason, **more)
        if ms > max(config.scaled(config.SLOW_CALL_S), config.SLOW_CALL_LEAST_S) * 1000:
            log("slow_supplier_call", "warning", run=self.run, instance=self.inst, call=self.name, line=self.line,
                ms=round(ms), status=status)  # fmt: skip

    def wait(self, seconds: float) -> bool:
        """Sleep before the next try; False when the call has no time left for one."""
        if seconds + self.needs >= self.left():
            return False
        time.sleep(seconds)
        return True

    def retry(self, reason: str, waited: float) -> None:
        trace.emit(self.run, self.inst, "retry", self.name, line=self.line, reason=reason, waited=round(waited, 3))

    def give_up(self) -> None:
        """Counts toward the breaker that presses Stop after several failed calls in a row."""
        if self.guard:
            safety.supplier_call(False, self.run, self.inst, self.name, self.line)


def call(
    inp: dict,
    method: str,
    url: str,
    *,
    line: int | None,
    name: str,
    retry_timeouts: bool = True,
    before_try: Callable[[], None] | None = None,
    **request: object,
) -> httpx.Response:
    """A supplier call with 429 back-off and timeout retries, each visible in the trace.
    retry_timeouts=False raises httpx.TimeoutException the first time no answer comes: it may still land.
    before_try runs before every try, the first one too, and its time is not counted; what it raises ends
    the call with nothing sent. NotSent: a write (a POST, or anything with retry_timeouts=False) that had too
    little time left to hear its answer."""
    t = _Try(inp, name, line, write=method != "GET" or not retry_timeouts)
    send: Callable[..., httpx.Response] = http().request
    while True:
        if before_try:
            t.ask_first(before_try)
        t.start()
        short = t.timeout()  # the last try gets only the time that is left
        try:
            limit = {} if short is None else {"timeout": short}
            r = send(method, url, headers={"X-World": inp["world"]}, **request, **limit)
        except httpx.ConnectError:  # nobody took the request: like a 503
            if not _wait_away(t, "unreachable", 0.0):
                raise
            continue
        except httpx.TransportError as e:  # too slow, or the connection broke: the request may have landed
            if not _wait_no_answer(t, e, retry_timeouts):
                raise
            continue
        if r.status_code >= 500 and r.status_code != 503 and not retry_timeouts:
            # The server or a gateway failed on an order: the supplier may have taken it before that.
            # Same as a timeout: never resend blind, the caller looks it up first.
            t.tool(str(r.status_code), reason="TIMEOUT")
            raise httpx.TimeoutException(f"status {r.status_code}: the request may have landed", request=r.request)
        if r.status_code in (502, 503, 504):
            if not _wait_away(t, str(r.status_code), _retry_after(r)):
                r.raise_for_status()
            continue
        if r.status_code == 429:
            _wait_too_many(t, r)
            continue
        t.tool(str(r.status_code))
        if t.guard:
            safety.supplier_call(r.is_success, t.run, t.inst, name, line)
        r.raise_for_status()
        return r


def _wait_no_answer(t: _Try, e: httpx.TransportError, retry: bool) -> bool:
    """Wait before asking again; False when it must not be sent again or has been often enough. An order
    is never sent again from here: the caller gets a timeout and looks it up."""
    t.timeouts += 1
    t.tool("timeout" if isinstance(e, httpx.TimeoutException) else "dropped", reason="TIMEOUT")
    if not retry:
        if isinstance(e, httpx.TimeoutException):
            return False
        raise httpx.TimeoutException("the connection broke: the request may have landed") from e
    if t.timeouts <= config.TIMEOUT_RETRIES and t.wait(_spread(config.scaled(0.5) * 2**t.timeouts)):
        return True
    t.give_up()
    return False


def _wait_away(t: _Try, status: str, asked: float) -> bool:
    """503, or no connection at all: the supplier took nothing, so trying again is safe (502 and 504 too,
    for reads). `asked`: the wait the supplier named. False when it stayed away too long. If this worker
    dies meanwhile, the half-written record still forces a lookup."""
    t.unavailable += 1
    wait = min(_spread(asked or config.scaled(0.5) * 2**t.unavailable), config.scaled(30))
    t.tool(status)
    if t.unavailable > config.UNAVAILABLE_RETRIES or not t.wait(wait):
        t.give_up()
        return False
    t.retry("UNAVAILABLE", wait)
    return True


def _wait_too_many(t: _Try, r: httpx.Response) -> None:
    """429: wait as long as the supplier says, until the call's own time is used up."""
    wait = _spread(_retry_after(r) or 1.0)
    t.tool("429", retry_after=round(wait, 3))
    if not t.wait(wait):
        t.give_up()
        r.raise_for_status()
    t.retry("RATE_LIMIT", wait)
