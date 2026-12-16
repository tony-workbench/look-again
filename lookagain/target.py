"""Where the workflow engine runs: a local Dapr sidecar or Diagrid Catalyst.

`diagrid dev run --project look-again --id look-again -- <command>` (scripts/catalyst.sh)
gives the command DAPR_GRPC_ENDPOINT, DAPR_HTTP_ENDPOINT, DAPR_API_TOKEN and DAPR_APP_ID
for the Catalyst app identity. The Dapr SDK reads them itself, so the worker, the harness
and the web inbox use the same code on both targets; only these variables differ.
Every process the harness starts inherits them, so a restarted worker comes back under
the same project and app identity, which is what lets Catalyst hand it the same run.
"""
from __future__ import annotations

import os
from typing import TYPE_CHECKING
from urllib.parse import urlparse

if TYPE_CHECKING:
    from dapr.ext.workflow import DaprWorkflowClient

PROJECT = os.environ.get("LA_DIAGRID_PROJECT", "look-again")


def endpoint() -> str | None:
    return os.environ.get("DAPR_GRPC_ENDPOINT") or None


def name() -> str:
    """'catalyst' when the endpoint is a Diagrid one, 'remote' for any other endpoint, else 'local'."""
    ep = endpoint()
    if not ep:
        return "local"
    return "catalyst" if (urlparse(ep).hostname or "").endswith(".diagrid.io") else "remote"


def app_id() -> str:
    return os.environ.get("DAPR_APP_ID", "look-again")


def local_port() -> str:
    return os.environ.get("DAPR_GRPC_PORT", "50001")


def client() -> DaprWorkflowClient:
    """A workflow client for the current target (the SDK adds the Catalyst API token itself)."""
    import dapr.ext.workflow as wf
    if endpoint():
        return wf.DaprWorkflowClient()
    return wf.DaprWorkflowClient(host="127.0.0.1", port=local_port())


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
    import json
    import subprocess
    try:
        out = subprocess.run(["diagrid", "workflow", "get", instance, "--project", PROJECT, "--id", app_id(),
                              "-o", "json"], capture_output=True, text=True, timeout=60)
        data = json.loads(out.stdout)
    except Exception as e:  # the run itself is unaffected; say why the record is missing
        return {"error": type(e).__name__}
    return _keep(data)


def _keep(data: dict) -> dict:
    """The execution summary and one short row per history event (time, type, name)."""
    ex = data.get("execution", {}) if isinstance(data, dict) else {}
    keep = ("workflowId", "appId", "name", "status", "createdAt", "startAt", "endAt", "executionTimeMs")
    rows = [{"date": h.get("date"), "type": h.get("eventType"), "name": (h.get("metadata") or {}).get("name")}
            for h in (data.get("history") or []) if isinstance(h, dict)]
    return {"execution": {k: ex.get(k) for k in keep}, "event_count": (data.get("verification") or {}).get("eventCount"),
            "history": rows}
