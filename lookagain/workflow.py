"""The purchase run as one Dapr Workflow (runs on Diagrid Catalyst or a local sidecar).

Modes (same code, one switch), compared on the scoreboard:
  scratch     (1) restart from scratch: a new run re-reads, re-approves, re-orders all 161
  plain       (2) plain resume: Dapr resumes, line 123 is simply sent again, lines 124-161
                  are ordered with the data read at approval time
  reapprove   (3) whole-PO re-approval: Dapr resumes; after a restart all 161 lines are
                  re-read and if any changed the whole PO goes back to the manager
  look_again  (4) ours: read each remaining line right before ordering and let Rulegate decide
                  every order against the purchasing rules (policy/purchasing.md): look the
                  interrupted line up before resending, and re-ask only the line that changed

This file starts the worker (python -m lookagain.workflow). The workflows:
  workflow_run.py     purchase_run, the whole PO
  workflow_lines.py   ask_line and confirm_order, one line that waits for a person
  workflow_build.py   clear_to_build and replan_line, the deliveries
  workflow_base.py    what they share: versions, waits, the Dapr runtime
"""

from __future__ import annotations

import signal
import threading

from . import graph, model, rules, target, trace, workflow_base
from .workflow_base import rt
from .workflow_build import clear_to_build, replan_line
from .workflow_lines import ask_line, confirm_order
from .workflow_run import _not_approved, purchase_run

base = workflow_base
WORKFLOWS = (purchase_run, ask_line, confirm_order, clear_to_build, replan_line)
__all__ = ["WORKFLOWS", "_not_approved", "base", "main", "rt"]


def main() -> None:
    model.check_settings()  # a model asked for without its key stops here, with the key's name
    graph.setup()
    rt.start()
    if not target.lists_a_worker():
        raise SystemExit(target.NO_WORKER)
    trace.emit("_worker", "-", "boot", "worker_start")
    print("worker up, boot", trace.BOOT, flush=True)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *a: stop.set())
    stop.wait()
    rt.shutdown()
    rules.close_all()


if __name__ == "__main__":
    main()
