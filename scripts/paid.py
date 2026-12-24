"""One way for a script to make a paid request: show it first, send exactly what was shown, once.

Without --spend a script only prints its plan: every item, the model, the endpoint, the units, and what it costs at the
price you give. The plan has an id made from the requests themselves. To pay, run the same command again with that id:

    python scripts/voice.py --unit-price 0.0001 --max-usd 0.50                 # the plan, and its id
    python scripts/voice.py --unit-price 0.0001 --max-usd 0.50 --spend 3f9a2c41d0b7

A changed text, model or price makes another id, so an old yes never covers new work. Each request is written without
its key to runs/paid/<job>/ before it is sent, and marked there: one that was sent is never sent again by itself, also
when its answer was lost. Nothing is retried. Create runs/paid/STOP to stop before the next item.
Keys go only to the fixed endpoints below, redirects are refused, and downloads come only from the named hosts.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from email.message import Message
from pathlib import Path
from typing import IO
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lookagain import config  # noqa: E402
from lookagain.log import utc_now  # noqa: E402

ENDPOINTS = ("https://api.elevenlabs.io/v1/", "https://fal.run/")
DOWNLOAD_HOSTS = ("fal.media", "fal.run")  # and their subdomains
MAX_BYTES = 60_000_000
# What each service says it charged, when it says so.
CHARGE_HEADERS = ("character-cost", "x-fal-billable-units")


class PaidError(RuntimeError):
    """Nothing more was sent; the message says why."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would carry the key to another address."""

    def redirect_request(
        self, req: urllib.request.Request, fp: IO[bytes], code: int, msg: str, headers: Message, newurl: str
    ) -> None:
        return None


OPENER = urllib.request.build_opener(_NoRedirect())


@dataclass(frozen=True)
class Item:
    """One request. `about` is all of it that a person needs to approve it, and holds no key."""

    id: str
    url: str
    about: dict[str, object]
    units: int
    body: Callable[[], bytes]  # built when it is sent: one item may need an earlier item's answer
    content_type: str = "application/json"


@dataclass(frozen=True)
class Answer:
    body: bytes
    status: int
    seconds: float
    charged: str | None


def price(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not an amount") from None
    if not 0 < value < 1000:
        raise argparse.ArgumentTypeError("must be above 0 and below 1000")
    return value


def add_options(ap: argparse.ArgumentParser) -> None:
    ap.add_argument(
        "--unit-price", type=price, metavar="USD", help="what one unit costs, from the service's price page"
    )
    ap.add_argument("--max-usd", type=price, metavar="USD", help="refuse the job when it costs more than this")
    ap.add_argument("--spend", metavar="PLAN", help="really send and pay: the id the plan printed")


class Job:
    def __init__(
        self, name: str, unit: str, items: list[Item], unit_price: float | None, max_usd: float | None
    ) -> None:
        for item in items:
            if not item.url.startswith(ENDPOINTS):
                raise PaidError(f"{item.id}: {urlsplit(item.url).hostname} is not one of the paid endpoints")
        self.name, self.unit, self.items = name, unit, items
        self.unit_price, self.max_usd = unit_price, max_usd
        self.folder = config.RUNS / "paid" / name

    @property
    def cost(self) -> float | None:
        return None if self.unit_price is None else round(self.unit_price * sum(i.units for i in self.items), 4)

    @property
    def id(self) -> str:
        what = [[i.id, i.url, i.about, i.units] for i in self.items]
        text = json.dumps([self.name, what, self.unit_price, self.max_usd], sort_keys=True)
        return hashlib.sha256(text.encode()).hexdigest()[:12]

    def show(self) -> None:
        for i in self.items:
            print(f"  {i.id}: {i.units} {self.unit}, {json.dumps(i.about)[:160]}")
        ends = sorted(
            {urlsplit(i.url).scheme + "://" + str(urlsplit(i.url).hostname) + urlsplit(i.url).path for i in self.items}
        )
        cost = "unknown: give --unit-price" if self.cost is None else f"USD {self.cost:.4f}"
        cap = "none: give --max-usd" if self.max_usd is None else f"USD {self.max_usd:.2f}"
        models = ", ".join(sorted({str(i.about.get("model")) for i in self.items}))
        print(f"{len(self.items)} paid requests, {sum(i.units for i in self.items)} {self.unit}, model {models}")
        print(f"sent to {', '.join(ends)}\ncost {cost}, ceiling {cap}")
        print(f"Nothing was sent. To pay, run the same command again with --spend {self.id}")

    def approve(self, plan: str) -> None:
        """Refuse unless the id is this very plan's and its cost is known and under the ceiling."""
        if self.cost is None or self.max_usd is None:
            raise PaidError("--spend needs --unit-price and --max-usd")
        if self.cost > self.max_usd:
            raise PaidError(f"this costs USD {self.cost:.4f}, above the ceiling of USD {self.max_usd:.2f}")
        if plan != self.id:
            raise PaidError(
                f"{plan} is not this plan ({self.id}): something changed since it was shown. Look at it again"
            )

    def _note(self, item: Item) -> Path:
        text = json.dumps([item.url, item.about], sort_keys=True)
        return self.folder / f"{item.id}-{hashlib.sha256(text.encode()).hexdigest()[:12]}.json"

    def send(self, item: Item, key_header: dict[str, str], timeout: float = 600) -> Answer:
        """Send one item once. Its note says submitted before the request leaves and done after the answer is here."""
        if (config.RUNS / "paid" / "STOP").exists():
            raise PaidError("runs/paid/STOP is there: stopped before the next item")
        note = self._note(item)
        if note.exists():
            raise PaidError(
                f"{item.id} was already sent (see {note}). If its answer was lost, look at the service's own usage page "
                "first, then delete that file to send it again"
            )
        self.folder.mkdir(parents=True, exist_ok=True)
        for d in (self.folder.parent, self.folder):
            d.chmod(0o700)
        row: dict[str, object] = {
            "state": "submitted",
            "plan": self.id,
            "sent": utc_now(),
            "url": item.url,
            "request": item.about,
        }
        row |= {"units": item.units, "approved_usd": round((self.unit_price or 0) * item.units, 4)}
        body = item.body()
        note.touch(mode=0o600)
        note.write_text(json.dumps(row, indent=1) + "\n")
        req = urllib.request.Request(
            item.url, data=body, method="POST", headers={"Content-Type": item.content_type, **key_header}
        )
        try:
            answer = _read(req, timeout)
        except PaidError as e:
            note.write_text(
                json.dumps(row | {"state": "failed", "error": str(e), "charged": "not known"}, indent=1) + "\n"
            )
            raise PaidError(f"{item.id}: {e}. It is not sent again; the service may still have charged it") from None
        done = {
            "state": "done",
            "ended": utc_now(),
            "status": answer.status,
            "bytes": len(answer.body),
            "seconds": answer.seconds,
        }
        note.write_text(json.dumps(row | done | {"charged": answer.charged or "not reported"}, indent=1) + "\n")
        return answer


def _read(req: urllib.request.Request, timeout: float) -> Answer:
    begun = time.monotonic()
    try:
        with OPENER.open(req, timeout=timeout) as reply:
            body, status, head = reply.read(MAX_BYTES + 1), reply.status, reply.headers
    except urllib.error.HTTPError as e:  # also a refused redirect
        raise PaidError(f"the service answered {e.code}") from None
    except OSError as e:
        raise PaidError(f"no answer ({type(e).__name__})") from None
    if status != 200 or not body or len(body) > MAX_BYTES:
        raise PaidError(f"unusable answer: status {status}, {len(body)} bytes")
    charged = next((f"{h}: {head[h]}" for h in CHARGE_HEADERS if head.get(h)), None)
    return Answer(body, status, round(time.monotonic() - begun, 2), charged)


def keep(path: Path, data: bytes) -> None:
    """Write beside the final name and rename, so a cut never leaves half a file under the real name."""
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    part.write_bytes(data)
    part.replace(path)


def download(url: str, out: Path, starts: bytes, timeout: float = 120) -> dict[str, object]:
    """Fetch a result file. Returns what to record about it; the address itself is signed, so it is not in there."""
    where = urlsplit(url)
    host = where.hostname or ""
    if where.scheme != "https" or not any(host == h or host.endswith("." + h) for h in DOWNLOAD_HOSTS):
        raise PaidError(f"refused to download from {host or 'an address without a host'}")
    got = _read(urllib.request.Request(url), timeout)
    if not got.body.startswith(starts):
        raise PaidError(f"what came back for {out.name} is not the kind of file expected")
    keep(out, got.body)
    sha = hashlib.sha256(got.body).hexdigest()
    return {"status": got.status, "bytes": len(got.body), "seconds": got.seconds, "sha256": sha}
