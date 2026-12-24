"""Where the workflow engine runs: a local Dapr sidecar or Diagrid Catalyst.

`diagrid dev run --project look-again --id look-again -- <command>` (scripts/catalyst.sh)
gives the command DAPR_GRPC_ENDPOINT, DAPR_HTTP_ENDPOINT, DAPR_API_TOKEN and DAPR_APP_ID
for the Catalyst app identity. The Dapr SDK reads them itself, so the worker, the harness
and the web inbox use the same code on both targets; only these variables differ.
Every process the harness starts inherits them, so a restarted worker comes back under
the same project and app identity, which is what lets Catalyst hand it the same run.
"""

from __future__ import annotations

import json
import subprocess
import time
from typing import TYPE_CHECKING
from urllib.parse import urlparse

import httpx

from . import settings
from .log import log
from .redact import redact

if TYPE_CHECKING:
    from dapr.ext.workflow import DaprWorkflowClient

PROJECT = settings.text("LA_DIAGRID_PROJECT")
WORKER_SEEN_S = 20.0  # a sidecar lists a new worker within a second
WORKER_LOOK_S = 0.2
NO_WORKER = (
    "The Dapr sidecar does not list this worker, so no run would go on. "
    "Run scripts/stack.sh restart-dapr, then start the worker again: a run that waits carries on from where it was."
)


def endpoint() -> str | None:
    return settings.find("DAPR_GRPC_ENDPOINT")


def name() -> str:
    """'catalyst' when the endpoint is a Diagrid one, 'remote' for any other endpoint, else 'local'."""
    ep = endpoint()
    if not ep:
        return "local"
    return "catalyst" if (urlparse(ep).hostname or "").endswith(".diagrid.io") else "remote"


def app_id() -> str:
    return settings.text("DAPR_APP_ID")


def local_port() -> str:
    return settings.text("DAPR_GRPC_PORT")


def client() -> DaprWorkflowClient:
    """A workflow client for the current target (the SDK adds the Catalyst API token itself)."""
    import dapr.ext.workflow as wf

    if endpoint():
        return wf.DaprWorkflowClient()
    return wf.DaprWorkflowClient(host="127.0.0.1", port=local_port())


def lists_a_worker(wait_s: float = WORKER_SEEN_S) -> bool:
    """Whether the local sidecar knows of a connected worker. After a kill at an unlucky moment Dapr 1.17.21 can stop
    registering workers for good: a new one connects without an error and is never given work. Only a local sidecar
    is asked; a hosted engine has no such page."""
    if name() != "local":
        return True
    url = f"http://127.0.0.1:{settings.text('DAPR_HTTP_PORT')}/v1.0/metadata"
    until = time.monotonic() + wait_s
    while True:
        try:
            if (httpx.get(url, timeout=2, trust_env=False).json().get("workflows") or {}).get("connectedWorkers"):
                return True
        except (httpx.HTTPError, ValueError):
            pass  # not ready yet, or not a sidecar: asked again until the time is up
        if time.monotonic() >= until:
            return False
        time.sleep(WORKER_LOOK_S)


def describe(instance: str | None = None) -> dict:
    """What a result file records about the engine, without any credential."""
    out = {"target": name(), "app_id": app_id()}
    if name() == "catalyst":
        out["project"] = PROJECT
        out["console"] = "https://catalyst.diagrid.io/workflows/executions"
        if instance:
            out["status_command"] = f"diagrid workflow get {instance} --project {PROJECT} --id {app_id()} -o json"
    return out


def catalyst_record(instance: str) -> dict | None:
    """Catalyst's own record of the run (`diagrid workflow get`), kept next to the result so a
    reviewer can see the same instance id, status and history on the Diagrid side. Only the
    fields below are kept; nothing that could hold a credential."""
    if name() != "catalyst":
        return None
    cmd = ["diagrid", "workflow", "get", instance, "--project", PROJECT, "--id", app_id(), "-o", "json"]
    failed: dict = {}
    for _ in range(2):  # one more try: the record can be a moment behind the run
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as e:  # the run itself is unaffected; say why it is missing
            failed = {"error": type(e).__name__}
            continue
        if out.returncode:
            said = (out.stderr or "").strip().splitlines()
            failed = {"error": "diagrid_failed", "exit": out.returncode, "said": redact(said[-1]) if said else None}
            continue
        try:
            return _keep(json.loads(out.stdout))
        except ValueError:
            failed = {"error": "not_json", "exit": 0}
    log("catalyst_record_missing", "warning", instance=instance, **failed)
    return failed


def _keep(data: dict) -> dict:
    """The execution summary and one short row per history event (time, type, name)."""
    ex = data.get("execution", {}) if isinstance(data, dict) else {}
    keep = ("workflowId", "appId", "name", "status", "createdAt", "startAt", "endAt", "executionTimeMs")
    rows = [
        {"date": h.get("date"), "type": h.get("eventType"), "name": (h.get("metadata") or {}).get("name")}
        for h in (data.get("history") or [])
        if isinstance(h, dict)
    ]
    return {
        "execution": {k: ex.get(k) for k in keep},
        "event_count": (data.get("verification") or {}).get("eventCount"),
        "history": rows,
    }
