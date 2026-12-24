# /// script
# requires-python = ">=3.11"
# dependencies = ["httpx==0.28.1"]
# ///
"""Workflow histories kept in Diagrid's own archive format, written into Catalyst when it has room.

Catalyst's free plan holds 64 MB of workflow state, less than a full test batch writes. Before a
finished execution is purged it is exported with `diagrid workflow archive export` (the instance,
its status and its whole raw history) to runs/catalyst-archive/<app>-<instance>.json. This script
lists those archives and writes them into the project's Catalyst key-value store (`kvstore`,
through the Dapr state API) under `archive/<instance>`, skipping any already written. `upload` also
sends the key-value writes and pub/sub messages Catalyst refused for its quota
(runs/catalyst-outbox/, kept by lookagain/outbox.py).

  python scripts/catalyst_archive.py list
  python scripts/catalyst_archive.py upload [--limit N]                            # says what it would write
  scripts/catalyst.sh python scripts/catalyst_archive.py upload --apply [--limit N]    # writes, reads each one back
  scripts/catalyst.sh python scripts/catalyst_archive.py check <instance>          # compare one with its file
  python scripts/catalyst_archive.py purge [--apply]    # remove from Catalyst's workflow store what is safely archived

Nothing is written or removed without --apply. A key counts as uploaded only after it was read back
and equals its file. `diagrid workflow archive print <file>` decodes an archive's history.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lookagain import settings  # noqa: E402

DIR = ROOT / "runs" / "catalyst-archive"
OUTBOX = ROOT / "runs" / "catalyst-outbox"
STORE = settings.text("LA_ARCHIVE_STORE")
LIVE_KEYS = {"look-again-stop"}  # live switches: what they held then means nothing now, so never written back


class ArchiveError(RuntimeError):
    """Stopped. The message holds a status and a key, never the service's reply."""


@dataclass(frozen=True)
class Archive:
    path: Path
    instance: str
    app: str
    status: str

    def value(self) -> dict:
        return json.loads(self.path.read_text())


@dataclass(frozen=True)
class Store:
    """Catalyst's Dapr API, as scripts/catalyst.sh gives it."""

    base: str
    head: dict[str, str]

    def _checked(self, r: httpx.Response, what: str) -> httpx.Response:
        if r.status_code >= 300:
            raise ArchiveError(f"stopped at {what}: status {r.status_code}")
        return r

    def write(self, store: str, key: str, value: object) -> None:
        url = f"{self.base}/v1.0/state/{store}"
        self._checked(httpx.post(url, headers=self.head, json=[{"key": key, "value": value}], timeout=60), key)

    def delete(self, store: str, key: str) -> None:
        url = f"{self.base}/v1.0/state/{store}/{quote(key, safe='')}"
        self._checked(httpx.delete(url, headers=self.head, timeout=30), key)

    def read(self, store: str, key: str) -> object | None:
        url = f"{self.base}/v1.0/state/{store}/{quote(key, safe='')}"
        r = self._checked(httpx.get(url, headers=self.head, timeout=30), key)
        return r.json() if r.status_code == 200 and r.content else None

    def publish(self, message: dict) -> None:
        topic = f"{message['pubsubname']}/{message['topic']}"
        url = f"{self.base}/v1.0/publish/{topic}"
        self._checked(httpx.post(url, headers=self.head, json=message["data"], timeout=30), topic)


def connect() -> Store:
    ep, tok = settings.find("DAPR_HTTP_ENDPOINT"), settings.find("DAPR_API_TOKEN")
    if not ep or not tok:
        raise ArchiveError("run under scripts/catalyst.sh: it gives the Catalyst endpoint and token")
    return Store(ep.rstrip("/"), {"dapr-api-token": tok})


def _done_file() -> Path:
    return DIR / "uploaded.json"  # instance ids already in the key-value store


def uploaded() -> set[str]:
    return set(json.loads(_done_file().read_text())) if _done_file().exists() else set()


def archives() -> list[Archive]:
    out = []
    for p in sorted(DIR.glob("*.json")):
        if p != _done_file():
            w = json.loads(p.read_text())["workflow"]
            out.append(Archive(p, w["instanceId"], w["appId"], w["runtimeStatus"]))
    return out


# --- the outbox -----------------------------------------------------------------------------------------


def _lines(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()] if path.exists() else []


def _take(name: str) -> tuple[Path | None, list[dict]]:
    """Move a kept file aside before reading it, so a line a running process adds meanwhile goes to a new file."""
    f, busy = OUTBOX / name, OUTBOX / (name + ".sending")
    if f.exists() and not busy.exists():
        f.rename(busy)
    return (busy, _lines(busy)) if busy.exists() else (None, [])


def _done(busy: Path) -> None:
    busy.rename(busy.with_name(busy.name.replace(".sending", f".written-{int(time.time())}")))


def _newest(items: list[dict]) -> dict[tuple[str, str], dict]:
    """The last write of each key, without the live switches."""
    return {(x["store"], x["key"]): x for x in items if x["key"] not in LIVE_KEYS}


def _stored(x: dict) -> object:
    """The value as JSON, not as a string of it."""
    try:
        return json.loads(x["value"])
    except ValueError:
        return x["value"]


def send_outbox(to: Store) -> None:
    """Writes Catalyst refused for its quota: the latest value of each key, read back, then every message in
    the order it was kept. A file is moved aside once all of it is written."""
    busy, items = _take("state.jsonl")
    if busy:
        last = _newest(items)
        for (store, key), x in last.items():
            want = None if x.get("delete") else _stored(x)
            if want is None:
                to.delete(store, key)
            else:
                to.write(store, key, want)
            if to.read(store, key) != want:
                raise ArchiveError(f"{key} does not read back as written")
        _done(busy)
        print(f"key-value store: {len(last)} keys written and read back; live switches are never written back")
    busy, messages = _take("publish.jsonl")
    if busy:
        for i, m in enumerate(messages):
            try:
                to.publish(m)
            except ArchiveError:  # keep what is left for the next try
                busy.write_text("".join(json.dumps(x) + "\n" for x in messages[i:]))
                raise
        _done(busy)
        print(f"pub/sub: {len(messages)} messages published")


# --- the commands ---------------------------------------------------------------------------------------


def show() -> None:
    files, done = archives(), uploaded()
    size = sum(a.path.stat().st_size for a in files) / 1e6
    waiting = sum(a.instance not in done for a in files)
    print(f"{len(files)} archives, {size:.1f} MB; {len(done)} written to Catalyst, {waiting} waiting")


def upload(limit: int, apply: bool) -> None:
    done = uploaded()
    todo = [a for a in archives() if a.instance not in done]
    todo = todo[:limit] if limit else todo
    if not apply:
        keys = len(_newest(_lines(OUTBOX / "state.jsonl") or _lines(OUTBOX / "state.jsonl.sending")))
        messages = len(_lines(OUTBOX / "publish.jsonl") or _lines(OUTBOX / "publish.jsonl.sending"))
        for a in todo:
            print(f"  would write archive/{a.instance} ({a.path.stat().st_size / 1e3:.0f} kB)")
        print(f"{len(todo)} archives, {keys} refused keys and {messages} refused messages would be sent; nothing was")
        return
    to = connect()
    send_outbox(to)
    for a in todo:
        value = a.value()
        to.write(STORE, f"archive/{a.instance}", value)  # quota or anything else: stops, the rest stay waiting
        if to.read(STORE, f"archive/{a.instance}") != value:
            raise ArchiveError(f"archive/{a.instance} does not read back as written")
        done.add(a.instance)
        _done_file().write_text(json.dumps(sorted(done)))
    print(f"{len(todo)} archives written and read back; {len(done)} in Catalyst")


def check(instance: str) -> bool:
    got = connect().read(STORE, f"archive/{instance}")
    file = next((a for a in archives() if a.instance == instance), None)
    if not isinstance(got, dict):
        print(f"{instance}: not in Catalyst")
        return False
    same = file is not None and file.value() == got
    against = (
        "equal to its file here"
        if same
        else "no file here to compare with"
        if file is None
        else "DIFFERENT from its file"
    )
    print(f"{instance}: {len(got['history'])} history events, {got['workflow']['runtimeStatus']}, {against}")
    return same or file is None


def purge(apply: bool) -> None:
    """Remove finished executions from Catalyst's workflow store, only those archived here and in its key-value store."""
    done, project = uploaded(), settings.text("LA_DIAGRID_PROJECT")
    safe = [a for a in archives() if a.instance in done]
    if not apply:
        for a in safe:
            print(f"  would purge {a.instance} ({a.status})")
        print(f"{len(safe)} archived executions would be purged from project {project}; nothing was")
        return
    for a in safe:
        argv = [
            "diagrid",
            "workflow",
            "purge",
            "--project",
            project,
            "--id",
            a.app,
            "--instance-id",
            a.instance,
            "--approve",
        ]
        if subprocess.run(argv, capture_output=True).returncode:
            print(f"{a.instance}: not purged (already gone, or refused)")
        else:
            print(f"{a.instance}: purged")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["list", "upload", "check", "purge"])
    ap.add_argument("instance", nargs="?", help="for check")
    ap.add_argument("--limit", type=int, default=0, help="upload at most this many archives")
    ap.add_argument("--apply", action="store_true", help="really write or purge")
    a = ap.parse_args()
    if a.cmd == "list":
        show()
    elif a.cmd == "upload":
        upload(a.limit, a.apply)
    elif a.cmd == "purge":
        purge(a.apply)
    elif not a.instance:
        ap.error("check needs an instance")
    else:
        return 0 if check(a.instance) else 1
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ArchiveError as e:
        raise SystemExit(f"catalyst_archive: {e}") from None
