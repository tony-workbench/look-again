"""Writes Catalyst refused for its plan's quota, kept locally in Dapr's own formats until it takes them.

When Diagrid Catalyst answers a key-value write or a pub/sub publish with "quota exceeded" (HTTP 429,
gRPC RESOURCE_EXHAUSTED), the write is appended to runs/catalyst-outbox/:

  state.jsonl    one Dapr state item per line: {"store", "key", "value"} (a delete has "delete": true)
  publish.jsonl  one CloudEvent per line, as Dapr's pub/sub sends it (specversion, id, source, type,
                 datacontenttype, pubsubname, topic, data)

`scripts/catalyst_archive.py upload` writes them to Catalyst (latest value per key; every message in order)
next to the workflow archives. Nothing here is read back by a run: on this machine the file switch
(runs/STOP) holds Stop and the buyer asks the supplier when a confirmation does not come by pub/sub.
"""

from __future__ import annotations

import json
import re
import threading
import time
import uuid

from . import config

DIR = config.RUNS / "catalyst-outbox"
_lock = threading.Lock()


def refused_for_quota(e: BaseException) -> bool:
    """True for "too many" only: HTTP 429, gRPC RESOURCE_EXHAUSTED, or a message that names the quota."""
    said = f"{type(e).__name__} {e}"
    return bool(re.search(r"RESOURCE_EXHAUSTED|\b429\b|quota", said, re.IGNORECASE))


def _append(name: str, item: dict) -> None:
    with _lock:
        DIR.mkdir(parents=True, exist_ok=True)
        with (DIR / name).open("a") as f:
            f.write(json.dumps({**item, "kept_at": time.time()}) + "\n")


def state(store: str, key: str, value: str | None) -> None:
    """One key's new value; None deletes it."""
    _append("state.jsonl", {"store": store, "key": key, **({"delete": True} if value is None else {"value": value})})


def publish(pubsub: str, topic: str, data: str, source: str = "look-again") -> None:
    """One message, as Dapr would have sent it."""
    _append(
        "publish.jsonl",
        {
            "specversion": "1.0",
            "id": str(uuid.uuid4()),
            "source": source,
            "type": "com.dapr.event.sent",
            "datacontenttype": "application/json",
            "pubsubname": pubsub,
            "topic": topic,
            "data": json.loads(data),
        },
    )
