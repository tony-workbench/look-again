"""What scripts/stack.sh runs: each service's command, ports and login, and the question that shows it works."""

from __future__ import annotations

import base64
import json
import secrets
import socket
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lookagain import settings  # noqa: E402
from scripts import pins  # noqa: E402

LOOPBACK = {"127.0.0.1", "localhost", "::1"}
# Settings that hold an address of this stack, and those that belong to a hosted Dapr.
ADDRESSES = ("NEO4J_URI", "LA_RELATE_HTTP", "LA_RELATE_MCP", "LA_DISTRIBUTOR_URL")
HOSTED = ("DAPR_GRPC_ENDPOINT", "DAPR_HTTP_ENDPOINT")
# Ports with no setting of their own: they move with LA_PORT_OFFSET.
INNER = {
    "placement_health": 58080,
    "placement_metrics": 59090,
    "placement_raft": 8201,
    "scheduler_health": 58081,
    "scheduler_metrics": 59092,
    "etcd_client": 2379,
    "etcd_peer": 2380,
    "dapr_metrics": 59091,
    "dapr_internal": 50011,
}
_OPEN = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # these are local: never through a proxy


class StackError(RuntimeError):
    """The stack cannot start or stop; the message says what to do."""


@dataclass(frozen=True)
class Service:
    name: str
    ports: tuple[int, ...]
    argv: tuple[str, ...]
    ask: Callable[[], None]  # one real question; raises when the answer is wrong
    env: dict[str, str] = field(default_factory=dict)
    wait_s: float = 20.0


def _is_default(name: str) -> bool:
    return settings.find(name) == settings.SETTINGS[name].default


def _shift(name: str, port: int) -> int:
    return port + (settings.whole("LA_PORT_OFFSET") if _is_default(name) else 0)


def local_address(name: str) -> int:
    """The port in a setting that holds an address. Refuses one that is not on this machine."""
    url = urlsplit(settings.text(name))
    if url.hostname not in LOOPBACK or url.username or url.password:
        raise StackError(f"{name} points off this machine (or holds a login). Unset it to start the local stack.")
    if url.port is None:
        raise StackError(f"{name} names no port")
    return _shift(name, url.port)


def check_local(target: str) -> None:
    """Refuse settings that would make a 'local' run talk to a hosted service."""
    for name in ADDRESSES:
        local_address(name)
    if target == "local":
        for name in (*HOSTED, "DAPR_API_TOKEN"):
            if settings.find(name):
                raise StackError(
                    f"{name} is set, so a local run would reach a hosted Dapr. Unset it, or use LA_TARGET=catalyst."
                )


def ports() -> dict[str, int]:
    offset = settings.whole("LA_PORT_OFFSET")
    named = {
        "bolt": local_address("NEO4J_URI"),
        "http": local_address("LA_RELATE_HTTP"),
        "mcp": local_address("LA_RELATE_MCP"),
        "supplier": local_address("LA_DISTRIBUTOR_URL"),
    }
    for key, name in (
        ("redis", "LA_REDIS_PORT"),
        ("placement", "LA_PLACEMENT_PORT"),
        ("scheduler", "LA_SCHEDULER_PORT"),
        ("dapr_grpc", "DAPR_GRPC_PORT"),
        ("dapr_http", "DAPR_HTTP_PORT"),
        ("web", "LA_WEB_PORT"),
    ):
        named[key] = _shift(name, settings.whole(name))
    return named | {k: v + offset for k, v in INNER.items()}


def exports(p: dict[str, int]) -> dict[str, str]:
    """The settings that point the rest of the repository at these ports."""
    return {
        "NEO4J_URI": f"bolt://127.0.0.1:{p['bolt']}",
        "LA_RELATE_HTTP": f"http://127.0.0.1:{p['http']}",
        "LA_RELATE_MCP": f"http://127.0.0.1:{p['mcp']}/mcp",
        "LA_DISTRIBUTOR_URL": f"http://127.0.0.1:{p['supplier']}",
        "DAPR_GRPC_PORT": str(p["dapr_grpc"]),
        "DAPR_HTTP_PORT": str(p["dapr_http"]),
        "LA_WEB_PORT": str(p["web"]),
    }


# --- logins ---------------------------------------------------------------------------------------------


def login(path: Path, user: str) -> str:
    """'user:password' from this file, made on first use; only this user can read it."""
    if not path.exists() or not path.read_text().strip():
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.touch(mode=0o600)
        path.chmod(0o600)
        path.write_text(f"{user}:{secrets.token_hex(16)}\n")
    return path.read_text().strip()


# --- questions ------------------------------------------------------------------------------------------


def _get(url: str, *, auth: str = "", body: dict | None = None, timeout: float = 3) -> tuple[int, str]:
    head = {"Accept": "application/json, text/event-stream"}
    if auth:
        head["Authorization"] = "Basic " + base64.b64encode(auth.encode()).decode()
    if body is not None:
        head["Content-Type"] = "application/json"
    req = urllib.request.Request(url, headers=head, data=None if body is None else json.dumps(body).encode())
    with _OPEN.open(req, timeout=timeout) as reply:
        return reply.status, reply.read(1_000_000).decode()


def ask_relate(port: int, auth: str) -> None:
    """RETURN 1 with this checkout's login, so another Relate does not pass for ours."""
    _, text = _get(f"http://127.0.0.1:{port}/db/neo4j/query/v2", auth=auth, body={"statement": "RETURN 1 AS ok"})
    if json.loads(text)["data"]["values"] != [[1]]:
        raise StackError("Relate gave a wrong answer to RETURN 1")


def ask_mcp(port: int, auth: str) -> None:
    hello = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "stack", "version": "1"},
        },
    }
    _, text = _get(f"http://127.0.0.1:{port}/mcp", auth=auth, body=hello)
    if "serverInfo" not in text:
        raise StackError("Relate's MCP server did not introduce itself")


def ask_redis(port: int) -> None:
    with socket.create_connection(("127.0.0.1", port), timeout=2) as s:
        s.sendall(b"PING\r\n")
        if not s.recv(64).startswith(b"+PONG"):
            raise StackError("Redis did not answer PING")


def ask_health(port: int, path: str = "/healthz") -> None:
    status, _ = _get(f"http://127.0.0.1:{port}{path}")
    if status not in (200, 204):
        raise StackError(f"health check answered {status}")


def ask_sidecar(port: int, app_id: str) -> None:
    ask_health(port, "/v1.0/healthz/outbound")
    _, text = _get(f"http://127.0.0.1:{port}/v1.0/metadata")
    if json.loads(text).get("id") != app_id:
        raise StackError("the Dapr sidecar runs another app")


def ask_supplier(port: int) -> None:
    _, text = _get(f"http://127.0.0.1:{port}/health")
    got = json.loads(text)
    if not got.get("ok") or got.get("service") != "supplier":
        raise StackError("what answers is not the simulated supplier")


# --- the services ---------------------------------------------------------------------------------------


def relate_pair(p: dict[str, int], store: Path, auth_file: Path) -> list[Service]:
    """One writer owns the store (Bolt for the workflow, HTTP for the audit page). A second, read-only process
    follows it over MCP with a login of its own, so whoever reads the run's memory cannot write to it."""
    relate = pins.require("relate")
    writer = login(auth_file, "lookagain")
    reader = login(auth_file.with_name("relate-read.auth"), "reader")
    serve = (relate, "serve", "--database", str(store))
    return [
        Service(
            "relate",
            (p["bolt"], p["http"]),
            (*serve, "--bolt", str(p["bolt"]), "--http", str(p["http"])),
            lambda: ask_relate(p["http"], writer),
            {"RELATE_AUTH": writer},
        ),
        Service(
            "relate-mcp",
            (p["mcp"],),
            (*serve, "--read-only=live", "--mcp", str(p["mcp"])),
            lambda: ask_mcp(p["mcp"], reader),
            {"RELATE_AUTH": reader},
        ),
    ]


def components(p: dict[str, int], runs: Path) -> Path:
    """components/ with this stack's Redis port in it."""
    out = runs / "components"
    out.mkdir(parents=True, exist_ok=True)
    for f in sorted((ROOT / "components").glob("*.yaml")):
        text = f.read_text()
        if "localhost:6380" not in text:
            raise StackError(f"{f.name} no longer names localhost:6380")
        (out / f.name).write_text(text.replace("localhost:6380", f"127.0.0.1:{p['redis']}"))
    return out


def dapr(p: dict[str, int], runs: Path) -> list[Service]:
    """Redis for the workflow's state, Dapr's placement and scheduler, and the sidecar. All on 127.0.0.1 only: Dapr's
    API has no password, and whoever reaches it can answer the manager's questions."""
    here, app = "127.0.0.1", settings.text("DAPR_APP_ID")
    return [
        Service(
            "redis",
            (p["redis"],),
            ("redis-server", "--port", str(p["redis"]), "--bind", here, "--save", "", "--appendonly", "no"),
            lambda: ask_redis(p["redis"]),
        ),
        Service(
            "placement",
            (p["placement"], p["placement_health"]),
            (
                *(pins.require("placement"), "--listen-address", here, "--port", str(p["placement"])),
                *("--healthz-listen-address", here, "--healthz-port", str(p["placement_health"])),
                *("--metrics-listen-address", here, "--metrics-port", str(p["placement_metrics"])),
                *("--initial-cluster", f"dapr-placement-0={here}:{p['placement_raft']}"),
            ),
            lambda: ask_health(p["placement_health"]),
        ),
        Service(
            "scheduler",
            (p["scheduler"], p["scheduler_health"]),
            (
                *(pins.require("scheduler"), "--listen-address", here, "--port", str(p["scheduler"])),
                *("--healthz-listen-address", here, "--healthz-port", str(p["scheduler_health"])),
                *("--metrics-listen-address", here, "--metrics-port", str(p["scheduler_metrics"])),
                *("--etcd-data-dir", str(runs / "etcd"), "--etcd-client-port", str(p["etcd_client"])),
                *("--etcd-initial-cluster", f"dapr-scheduler-server-0=http://localhost:{p['etcd_peer']}"),
                *("--override-broadcast-host-port", f"{here}:{p['scheduler']}"),
            ),
            lambda: ask_health(p["scheduler_health"]),
            wait_s=40,
        ),
        Service(
            "daprd",
            (p["dapr_grpc"], p["dapr_http"]),
            (
                *(pins.require("daprd"), "--app-id", app, "--dapr-listen-addresses", here),
                *("--dapr-grpc-port", str(p["dapr_grpc"]), "--dapr-http-port", str(p["dapr_http"])),
                *("--placement-host-address", f"{here}:{p['placement']}"),
                *("--scheduler-host-address", f"{here}:{p['scheduler']}"),
                *("--resources-path", str(components(p, runs)), "--log-level", settings.text("DAPR_LOG_LEVEL")),
                *("--metrics-listen-address", here, "--metrics-port", str(p["dapr_metrics"])),
                *("--dapr-internal-grpc-listen-address", here, "--dapr-internal-grpc-port", str(p["dapr_internal"])),
            ),
            lambda: ask_sidecar(p["dapr_http"], app),
            {"DAPR_HOST_IP": here},
            wait_s=40,
        ),
    ]


def supplier(p: dict[str, int], target: str) -> Service:
    """The simulated supplier. It publishes its order acknowledgements through Dapr; on Catalyst it runs as an app
    of its own, so it can use the project's pub/sub."""
    argv = (sys.executable, "-m", "lookagain.distributor")
    if target == "catalyst":
        project = settings.text("LA_DIAGRID_PROJECT")
        argv = ("diagrid", "dev", "run", "--project", project, "--id", "supplier", "--approve", "-y", "--", *argv)
    return Service(
        "supplier",
        (p["supplier"],),
        argv,
        lambda: ask_supplier(p["supplier"]),
        exports(p),
        wait_s=60 if target == "catalyst" else 20,
    )
