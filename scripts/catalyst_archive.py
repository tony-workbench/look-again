"""Workflow histories kept in Diagrid's own archive format, written into Catalyst when it has room.

Catalyst's free plan holds 64 MB of workflow state, less than a full test batch writes. Before a
finished execution is purged it is exported with `diagrid workflow archive export` (the instance,
its status and its whole raw history) to runs/catalyst-archive/<app>-<instance>.json. This script
lists those archives and writes them into the project's Catalyst key-value store (`kvstore`,
through the Dapr state API) under `archive/<instance>`, skipping any already written. `upload` also
sends the key-value writes and pub/sub messages Catalyst refused for its quota
(runs/catalyst-outbox/, kept by lookagain/outbox.py).

  python scripts/catalyst_archive.py list
  scripts/catalyst.sh python scripts/catalyst_archive.py upload [--limit N] [--dry-run]
  scripts/catalyst.sh python scripts/catalyst_archive.py check <instance>   # read one back

`diagrid workflow archive print <file>` decodes an archive's history.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from urllib.parse import quote

import httpx

ROOT = Path(__file__).resolve().parents[1]
DIR = ROOT / "runs" / "catalyst-archive"
DONE = DIR / "uploaded.json"   # instance ids already in the key-value store
STORE = os.environ.get("LA_ARCHIVE_STORE", "kvstore")


def archives() -> list[Path]:
    return sorted(p for p in DIR.glob("*.json") if p.name != DONE.name)


def _api() -> tuple[str, dict]:
    ep, tok = os.environ.get("DAPR_HTTP_ENDPOINT"), os.environ.get("DAPR_API_TOKEN")
    if not ep or not tok:
        sys.exit("run under scripts/catalyst.sh: it gives the Catalyst endpoint and token")
    return ep.rstrip("/") + f"/v1.0/state/{STORE}", {"dapr-api-token": tok}


OUTBOX = ROOT / "runs" / "catalyst-outbox"


LIVE_KEYS = {"look-again-stop"}   # live switches: what they held then means nothing now, so never written back


def _take(name: str) -> tuple[Path | None, list[dict]]:
    """Move a kept file aside before reading it, so a line a running process adds meanwhile goes to a new file."""
    f, busy = OUTBOX / name, OUTBOX / (name + ".sending")
    if f.exists() and not busy.exists():
        f.rename(busy)
    if not busy.exists():
        return None, []
    return busy, [json.loads(x) for x in busy.read_text().splitlines() if x.strip()]


def _done(busy: Path) -> None:
    busy.rename(busy.with_name(busy.name.replace(".sending", f".written-{int(time.time())}")))


def _outbox(state_url: str, head: dict) -> None:
    """Writes Catalyst refused for its quota (lookagain/outbox.py): the latest value of each key, then every
    message in the order it was kept. A file is moved aside once all of it is written."""
    base = state_url.rsplit("/v1.0/", 1)[0]
    busy, items = _take("state.jsonl")
    if busy:
        last = {}
        for x in items:
            last[(x["store"], x["key"])] = x
        skipped = sorted(k for _, k in last if k in LIVE_KEYS)
        for (store, key), x in last.items():
            if key in LIVE_KEYS:
                continue
            u = f"{base}/v1.0/state/{store}"
            try:
                value = json.loads(x["value"]) if "value" in x else None   # stored as JSON, not as a string of it
            except ValueError:
                value = x.get("value")
            r = (httpx.delete(f"{u}/{key}", headers=head, timeout=30) if x.get("delete")
                 else httpx.post(u, headers=head, json=[{"key": key, "value": value}], timeout=30))
            if r.status_code >= 300:
                sys.exit(f"key-value store: stopped at {key}: {r.status_code} {r.text[:200]}")
        _done(busy)
        print(f"key-value store: {len(last) - len(skipped)} keys written" + (f"; not written back (live switch): {skipped}" if skipped else ""))
    busy, msgs = _take("publish.jsonl")
    if busy:
        for i, m in enumerate(msgs):
            r = httpx.post(f"{base}/v1.0/publish/{m['pubsubname']}/{m['topic']}", headers=head, json=m["data"], timeout=30)
            if r.status_code >= 300:   # keep what is left for the next try
                busy.write_text("".join(json.dumps(x) + "\n" for x in msgs[i:]))
                sys.exit(f"pub/sub: stopped after {i} of {len(msgs)}: {r.status_code} {r.text[:200]}")
        _done(busy)
        print(f"pub/sub: {len(msgs)} messages published")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["list", "upload", "check"])
    ap.add_argument("instance", nargs="?")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    done = set(json.loads(DONE.read_text())) if DONE.exists() else set()
    files = archives()
    if a.cmd == "list":
        size = sum(p.stat().st_size for p in files)
        print(f"{len(files)} archives, {size / 1e6:.1f} MB; {len(done)} written to Catalyst, {len(files) - len(done & {json.loads(p.read_text())['workflow']['instanceId'] for p in files})} waiting")
        return
    url, head = _api()
    if a.cmd == "check":
        key = quote(f"archive/{a.instance}", safe="")
        r = httpx.get(f"{url}/{key}", headers=head, timeout=30)
        d = r.json() if r.status_code == 200 and r.content else None
        print(f"{a.instance}: " + (f"{len(d['history'])} history events, {d['workflow']['runtimeStatus']}" if d else f"not found ({r.status_code})"))
        return
    if not a.dry_run:
        _outbox(url, head)
    todo = [p for p in files if json.loads(p.read_text())["workflow"]["instanceId"] not in done]
    todo = todo[: a.limit] if a.limit else todo
    print(f"{len(todo)} to write" + (" (dry run)" if a.dry_run else ""))
    for p in todo:
        d = json.loads(p.read_text())
        inst = d["workflow"]["instanceId"]
        if a.dry_run:
            continue
        r = httpx.post(url, headers=head, json=[{"key": f"archive/{inst}", "value": d}], timeout=60)
        if r.status_code >= 300:   # quota or anything else: stop, the rest stay waiting
            sys.exit(f"stopped at {inst}: {r.status_code} {r.text[:200]}")
        done.add(inst)
        DONE.write_text(json.dumps(sorted(done)))
    print(f"written; {len(done)} archives in Catalyst")


if __name__ == "__main__":
    main()
