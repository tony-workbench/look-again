"""Who may ask the console for what. `gate()` builds the check from plain values (the keys, the
addresses, the paths), so a test can build one with its own; web.py wires in the real ones.

A request from this computer needs no key. One from another machine must carry an inbox key (`?k=...`
or the x-inbox-key header), and the key opens only what the inbox page needs: the questions, an answer,
Stop and Resume. There are two keys, the manager's and the director's, so one key cannot give both
signatures. Starting a run, pulling the plug and the recorded data stay on the console's computer.

Two more checks keep other web pages out, also pages open in a browser on this computer: the Host
header must name this console (no DNS rebinding), and a POST must be JSON (a page on another site
cannot send that without the browser asking this console first, which it refuses). No page may put
the console in a frame, where a click could land on Approve.
"""

from __future__ import annotations

import re
import secrets
import threading
import time
import uuid
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from fastapi import Request
from fastapi.responses import JSONResponse, Response

from . import config
from .log import log

MAX_BODY = 64 * 1024  # an answer or a button press is a few hundred bytes


def _import_map() -> str:
    """The hash that lets the demo page's one inline script (its import map) run; the page names it itself."""
    try:
        found = re.search(r"'sha256-[A-Za-z0-9+/=]+'", (config.ROOT / "demo" / "index.html").read_text())
    except OSError:
        return ""
    return f" {found.group()}" if found else ""


PAGE_HEADERS = {
    "content-security-policy": f"default-src 'self'; script-src 'self'{_import_map()}; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
    "media-src 'self' https://tony-workbench.github.io; object-src 'none'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",  # the inbox key is in the address
}
PHONE_PATHS = re.compile(r"/api/(inbox|safety|stop|resume|asks/[^/]+/(answer|lines))")
PUBLIC = re.compile(r"/static/.*|/demo/shared/.*|/inbox|/health|/demo/favicon\.svg")  # page code only, no data
ANSWER_PATH = re.compile(r"/api/asks/[^/]+/answer")

Next = Callable[[Request], Awaitable[Response]]


# shortcut: counted in this process only, so a restart or a second console starts from zero.
class Limits:
    """At most `most` events in `per` seconds for each name; `wait` says how long until the next one."""

    def __init__(self, most: dict[str, int], per: float = 60.0) -> None:
        self.most, self.per = most, per
        self._seen: dict[tuple[str, str], deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def wait(self, what: str, who: str, count: bool = True) -> float:
        """0 when it may go on (and it is counted), else the seconds to wait."""
        now = time.monotonic()
        with self._lock:
            if len(self._seen) > 10_000:  # many addresses: forget the ones with nothing recent
                for k in [k for k, q in self._seen.items() if not q or now - q[-1] > self.per]:
                    del self._seen[k]
            q = self._seen[what, who]
            while q and now - q[0] > self.per:
                q.popleft()
            if len(q) >= self.most[what]:
                return max(1.0, self.per - (now - q[0]))
            if count:
                q.append(now)
            return 0.0

    def clear(self) -> None:
        with self._lock:
            self._seen.clear()


@dataclass
class Gate:
    keys: dict[str, str]  # role -> its key
    names: set[str]  # the Host names this console answers to
    local: set[str]  # client addresses that count as this computer
    refused: Callable[[dict[str, object]], None]  # keeps a record of each refusal
    phone_paths: re.Pattern[str] = PHONE_PATHS
    public: re.Pattern[str] = PUBLIC
    limits: Limits = field(default_factory=lambda: Limits({"wrong_key": 10, "stop": 30, "answer": 60}))

    def role_of(self, key: str) -> str | None:
        """The role a key belongs to. Every key is compared, in constant time."""
        found = None
        for role, k in self.keys.items():
            if secrets.compare_digest(key.encode(), k.encode()):
                found = role
        return found

    def check(self, request: Request) -> tuple[int, str, str] | None:
        """None when the request may go on (request.state.role is set), else (status, code, sentence)."""
        path, method = request.url.path, request.method
        if request.headers.get("host", "").rsplit(":", 1)[0] not in self.names:
            return 403, "WRONG_ADDRESS", "this console answers only to its own address"
        if method == "POST":
            if not request.headers.get("content-type", "").startswith("application/json"):
                return 403, "NOT_JSON", "send JSON"
            length = request.headers.get("content-length", "")
            if not (length.isdigit() and int(length) <= MAX_BODY):
                return 413, "TOO_LARGE", "send at most 64 KB, with its length"
        host = request.client.host if request.client else ""
        key = request.query_params.get("k") or request.headers.get("x-inbox-key") or ""
        role = self.role_of(key) if key else None
        request.state.role = role
        request.state.local = host in self.local
        if host not in self.local and not self.public.fullmatch(path):
            if self.limits.wait("wrong_key", host, count=False):
                return 429, "TOO_MANY_REQUESTS", "too many wrong keys from this address; wait a minute"
            if role is None:
                self.limits.wait("wrong_key", host)
                return 401, "INBOX_KEY", "open the link shown on the live run page (it carries the inbox key)"
            if not self.phone_paths.fullmatch(path):
                return (
                    403,
                    "NOT_ALLOWED",
                    ("the inbox key opens the inbox only; use the console on its own computer for this"),
                )
        what = "stop" if path in ("/api/stop", "/api/resume") else "answer" if ANSWER_PATH.fullmatch(path) else None
        if method == "POST" and what and self.limits.wait(what, host):
            return 429, "TOO_MANY_REQUESTS", "too many presses in a minute; wait a moment and press again"
        return None


def gate(g: Gate) -> Callable[[Request, Next], Awaitable[Response]]:
    """The middleware: every request gets an id, is checked, and a refusal leaves a record."""

    async def only_with_the_key(request: Request, call_next: Next) -> Response:
        t, rid = time.monotonic(), uuid.uuid4().hex[:16]
        request.state.request_id = rid
        no = g.check(request)
        path = request.url.path
        if no:
            status, code, why = no
            host = request.client.host if request.client else None
            g.refused({"request": rid, "path": path[:200], "method": request.method, "code": code, "from": host})
            extra = {"retry-after": "60"} if status == 429 else {}
            response: Response = JSONResponse({"detail": why, "code": code}, status_code=status, headers=extra)
        else:
            response = await call_next(request)
        response.headers.update(PAGE_HEADERS)
        response.headers["x-request-id"] = rid
        # live state is never shown from a cache; a page and its scripts are asked for again each time
        response.headers["cache-control"] = "no-store" if path.startswith("/api/") else "no-cache"
        if request.method != "GET" or response.status_code >= 400:  # a page that polls would fill the log
            log(
                "request",
                "warning" if response.status_code >= 400 else "info",
                request=rid,
                route=path[:200],
                method=request.method,
                status=response.status_code,
                ms=round((time.monotonic() - t) * 1000, 1),
            )
        return response

    return only_with_the_key
