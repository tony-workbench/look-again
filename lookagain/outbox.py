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
import threading
import time
import uuid

from . import config

DIR = config.RUNS / "catalyst-outbox"
_lock = threading.Lock()


def refused_for_quota(e: BaseException) -> bool:
    t = f"{type(e).__name__} {e}"
    return "RESOURCE_EXHAUSTED" in t or "429" in t or "quota" in t.lower()


def _append(name: str, item: dict) -> None:
    with _lock:
        DIR.mkdir(parents=True, exist_ok=True)
        with (DIR / name).open("a") as f:
            f.write(json.dumps({**item, "kept_at": time.time()}) + "\n")


def state(store: str, key: str, value: str | None) -> None:
    _append("state.jsonl", {"store": store, "key": key, **({"value": value} if value is not None else {"delete": True})})


def publish(pubsub: str, topic: str, data: str, source: str = "look-again") -> None:
    _append("publish.jsonl", {"specversion": "1.0", "id": str(uuid.uuid4()), "source": source,
                              "type": "com.dapr.event.sent", "datacontenttype": "application/json",
                              "pubsubname": pubsub, "topic": topic, "data": json.loads(data)})
