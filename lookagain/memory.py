"""Read the run's memory the way an agent does: through Relate's MCP server, read-only.

scripts/stack.sh starts a second `relate serve --read-only=live --mcp 7688` on the same
store the workflow writes. It tails the writer's commits and offers only `read_cypher` and
`get_schema`, so whatever reads through it (the code that gathers the context for the
manager's card, an operator's agent) can see every receipt and order but cannot change one.
The client checks that the server offers exactly those two tools and refuses any other.

  python -m lookagain.memory why <po> <line>      # why a line was handled as it was
  python -m lookagain.memory changes <po> <since> # offers that moved after a time (epoch seconds)
  python -m lookagain.memory search <po> <words>  # find a part by words (full-text index)
  python -m lookagain.memory tools                # what the MCP server offers

Two ways to reach that server (LA_MEMORY_VIA):
  nasiko   through Nasiko's MCP gateway (POST {NASIKO_URL}/api/mcp) as the look-again agent, with
           the gateway token and connector from runs/nasiko-mcp.json (`python -m lookagain.nasiko
           setup`; NASIKO_MCP_TOKEN overrides the token). The gateway names the tools
           `<connector prefix>__read_cypher` and `<connector prefix>__get_schema`; the client strips
           the prefix and still refuses unless those two are all the gateway offers (besides its own
           nasiko_connect_toolkit; scripts/nasiko.sh sets MCP_TOOL_SEARCH_MODE=none so the gateway
           lists the real tools instead of its search meta-tools). Each call
           carries a traceparent naming the Dapr instance's trace, so Nasiko records it (an
           execute_tool span) in that trace. The default when runs/nasiko-mcp.json exists; if the
           gateway cannot be reached then, the client falls back to the direct path.
  direct   straight to Relate's MCP server (LA_RELATE_MCP) with Relate's Basic credential.
"""
from __future__ import annotations

import base64
import json
import os
import sys
import threading
import time

import httpx

from . import config, graph, trace


READ_ONLY_TOOLS = {"read_cypher", "get_schema"}
# The gateway adds this one tool of its own to every listing (it asks the user to connect an app
# account and never reaches Relate). Any other tool, from Relate or another connector, is refused.
GATEWAY_OWN = {"nasiko_connect_toolkit"}
_shared: "Memory | None" = None
_shared_lock = threading.Lock()


def shared() -> "Memory":
    """One session per worker process, opened on first use."""
    global _shared
    with _shared_lock:
        if _shared is None:
            _shared = Memory()
        return _shared


GATEWAY_FILE = config.RUNS / "nasiko-mcp.json"


def gateway() -> dict | None:
    """The gateway token and the Relate connector's tool prefix, or None when not set up."""
    if not GATEWAY_FILE.exists():
        return None
    try:
        g = json.loads(GATEWAY_FILE.read_text())
    except ValueError:
        return None
    if os.environ.get("NASIKO_MCP_TOKEN"):
        g["token"] = os.environ["NASIKO_MCP_TOKEN"]
    return g if g.get("token") and g.get("prefix") else None


def default_via() -> str:
    return os.environ.get("LA_MEMORY_VIA") or ("nasiko" if gateway() else "direct")


class Memory:
    def __init__(self, url: str | None = None, via: str | None = None):
        chosen = via or default_via()
        try:
            self._open(url, chosen)
        except PermissionError:   # a server that offers more than reading is never used
            raise
        except Exception as e:
            # The gateway was only the default (set up, not asked for): reach Relate directly, and say so.
            if url or via or os.environ.get("LA_MEMORY_VIA") or chosen != "nasiko":
                raise
            self._open(None, "direct")
            self.fell_back = type(e).__name__
            print(f"memory: Nasiko's MCP gateway not reachable ({self.fell_back}); reading Relate directly",
                  file=sys.stderr, flush=True)

    def _open(self, url: str | None, via: str) -> None:
        self.via, self.n, self._lock, self.prefix, self._sid = via, 0, threading.Lock(), "", None
        if via == "nasiko":
            g = gateway()
            if not g:
                raise RuntimeError("LA_MEMORY_VIA=nasiko but runs/nasiko-mcp.json is missing: run python -m lookagain.nasiko setup")
            self.url = url or os.environ.get("NASIKO_URL", "http://localhost:8080").rstrip("/") + "/api/mcp"
            self.prefix = g["prefix"] + "__"
            auth = "Bearer " + g["token"]
        else:
            self.url = url or config.RELATE_MCP
            auth = "Basic " + base64.b64encode(f"{config.NEO4J_USER}:{config.NEO4J_PASSWORD}".encode()).decode()
        self.h = {"Authorization": auth, "Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        r = self._rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                     "clientInfo": {"name": "look-again", "version": "1"}})
        self.server = r.get("serverInfo")
        if sid := getattr(self, "_sid", None):
            self.h["Mcp-Session-Id"] = sid
        httpx.post(self.url, headers=self.h, json={"jsonrpc": "2.0", "method": "notifications/initialized"}, timeout=10)
        offered = self._offered()
        mine = {n[len(self.prefix):] for n in offered if n.startswith(self.prefix)}
        other = {n for n in offered if not n.startswith(self.prefix)} - (GATEWAY_OWN if via == "nasiko" else set())
        if mine != READ_ONLY_TOOLS or other or len(offered) != len(set(offered)):
            raise PermissionError(f"{self.url} is not a read-only Relate MCP server (offers {sorted(offered)})")

    def _rpc(self, method: str, params: dict | None = None) -> dict:
        h = self.h
        if self.via == "nasiko" and (tp := trace.traceparent()):   # Nasiko files the call under this trace
            h = {**h, "traceparent": tp}
        with self._lock:   # one client is shared by the worker's concurrent activities
            self.n += 1
            r = httpx.post(self.url, headers=h, timeout=30,
                           json={"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}})
            r.raise_for_status()
            self._sid = r.headers.get("mcp-session-id") or getattr(self, "_sid", None)
        if r.headers.get("content-type", "").startswith("text/event-stream"):
            data = [l[5:].strip() for l in r.text.splitlines() if l.startswith("data:")]
            body = json.loads(data[-1])
        else:
            body = r.json()
        if "error" in body:
            raise RuntimeError(body["error"].get("message", "MCP error"))
        return body["result"]

    def _offered(self) -> list[str]:
        return [t["name"] for t in self._rpc("tools/list")["tools"]]

    def tools(self) -> list[str]:
        """The tools, as Relate names them (the gateway's connector prefix stripped)."""
        return [n[len(self.prefix):] for n in self._offered() if n.startswith(self.prefix)]

    def call(self, tool: str, arguments: dict) -> dict:
        if tool not in READ_ONLY_TOOLS:
            raise PermissionError(f"{tool} is not one of the read-only tools")
        res = self._rpc("tools/call", {"name": self.prefix + tool, "arguments": arguments})
        text = "".join(c.get("text", "") for c in res.get("content", []))
        if res.get("isError"):
            raise PermissionError(text)
        return json.loads(text)

    def read(self, statement: str, **params) -> list[dict]:
        return self.call("read_cypher", {"statement": statement, "parameters": params})["rows"]

    def why(self, po: str, line: int, min_seq: int | None = None, wait: float = 3.0) -> dict | None:
        """min_seq: the read just written. The read-only server follows the writer's commits,
        so wait (up to `wait` seconds) until that read is visible rather than use older history."""
        until = time.time() + wait
        while True:
            rows = self.read(graph.Q_WHY, po=po, line=line)
            w = rows[0] if rows else None
            seqs = [r.get("seq") or 0 for r in (w or {}).get("reads", [])]
            if min_seq is None or (seqs and max(seqs) >= min_seq) or time.time() > until:
                return w
            time.sleep(0.05)

    def changes(self, po: str, since: float) -> list[dict]:
        return self.read(graph.Q_CHANGES_SINCE, po=po, since=since)

    def search(self, po: str, words: str, k: int = 10, wait: float = 3.0) -> list[dict]:
        """The read-only server follows the writer's commits, so a PO saved a moment ago may not be
        visible yet: wait (up to `wait` seconds) until it is, as why() does."""
        until = time.time() + wait
        while not self.read("MATCH (po:PO {id: $po}) RETURN count(po) AS n", po=po)[0]["n"] and time.time() < until:
            time.sleep(0.05)
        return self.read(graph.Q_SEARCH_PARTS, po=po, **graph.search_params(words, k))


def main(argv: list[str]) -> None:
    m = Memory()
    cmd = argv[0] if argv else "tools"
    if cmd == "tools":
        out = {"server": m.server, "via": m.via, "tools": m.tools()}
    elif cmd == "why":
        out = m.why(argv[1], int(argv[2]))
    elif cmd == "changes":
        out = m.changes(argv[1], float(argv[2]))
    elif cmd == "search":
        out = m.search(argv[1], " ".join(argv[2:]))
    else:
        raise SystemExit(__doc__)
    print(json.dumps(out, indent=1, default=str))


if __name__ == "__main__":
    main(sys.argv[1:])
