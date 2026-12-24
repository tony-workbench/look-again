"""Runs the purchase workflow offline: Dapr's own replay executor, the real activities and supplier
simulator, and a graph kept in memory. No sidecar, no Relate, no model.

Every step replays the instance's whole history, as Dapr does after a restart, so a workflow that is
not deterministic fails here with Dapr's own error."""

import json
import logging
import time
from collections import defaultdict, deque
from datetime import datetime
from unittest import mock

import httpx
from dapr.ext.workflow._durabletask import worker as dt
from dapr.ext.workflow._durabletask.internal import helpers as ph
from dapr.ext.workflow._durabletask.internal import protos as pb
from fastapi.testclient import TestClient

from lookagain import bom, config, distributor, graph, trace, workflow

LINES = [2, 117, 123, 131, 140, 150]


class Graph:
    """The graph functions the activities call, on plain dicts."""

    def __init__(self):
        self.lines, self.rc, self.orders, self.asks = [], {}, {}, {}

    def patch(self, monkeypatch):
        for name in dir(self):
            if name in graph.__dict__ and not name.startswith("_"):
                monkeypatch.setattr(graph, name, getattr(self, name))
        quiet = ("save_offer", "save_deliveries", "save_package", "save_decision", "link_order_decision", "setup")
        for name in quiet:
            monkeypatch.setattr(graph, name, lambda *a, **k: None)

    def save_bom(self, po, run, mode, lines):
        self.lines = lines

    def quantities(self, po):
        keep = ("line", "mpn", "kind", "approved_price", "ppv")
        return [{**{k: x[k] for k in keep}, "qty": x["qty"]} for x in self.lines]

    def save_receipts(self, po, receipts, version, approver):
        for r in receipts:
            self.rc[r["line"]] = {"decision": None, "backorder_ok": False, **r, "version": version}

    def receipts(self, po):
        return dict(self.rc)

    def receipt(self, po, line):
        return self.rc.get(line)

    def budget(self, po, line, dist):
        approved = sum(r.get("approved_total") or r["qty"] * r["unit_price"] * (1 + r["ppv"]) for r in self.rc.values())
        spent = sum(o["qty"] * o["unit_price"] for k, o in self.orders.items() if k != (line, dist))
        return {"approved": approved, "spent": spent}

    def order_get(self, po, line, dist):
        return self.orders.get((line, dist))

    def order_begin(self, po, line, dist, ref, qty, price):
        row = {"status": "sent", "order_id": None, "customer_ref": ref, "qty": qty, "unit_price": price}
        self.orders.setdefault((line, dist), row)

    def order_complete(self, po, line, dist, ref, res, qty, price, how):
        self.orders[(line, dist)] = {
            "status": res.get("status", "accepted"),
            "order_id": res.get("order_id"),
            "customer_ref": ref,
            "qty": qty,
            "unit_price": price,
            "how": how,
        }

    def alternates(self, po, line, dist="dk"):
        both = next((x["mpn"] for x in self.lines if x["line"] == line and x["alt"]), None)
        return [{"mpn": both, "dist": d} for d in ("dk", "alt") if d != dist] if both else []

    def ask_create(self, ask_id, instance, event, po, lines, kind, card, level="manager"):
        row = {"id": ask_id, "instance": instance, "event": event, "lines": lines, "kind": kind, "card": card}
        self.asks.setdefault(ask_id, {**row, "level": level, "status": "open"})

    def ask_status(self, ask_id, status):
        self.asks[ask_id]["status"] = status

    def ask_escalate(self, ask_id, to, frm):
        self.asks[ask_id]["level"] = to

    def supplier_record(self, dist, po):
        return {"deliveries": 10, "on_time": 9, "late_weeks": 1.0, "from_look_again": 0, "source": "test"}

    def search_parts(self, po, words, k=10):
        return []


class RelateStore:
    """The same place in a run, with the graph functions left as they are: they talk to a real Relate."""

    def patch(self, monkeypatch):
        """Nothing is replaced."""

    @property
    def asks(self):
        return {a["id"]: _Ask({**a, "status": "open"}) for a in graph.asks_open()}


class _Ask(dict):
    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        if key == "status" and value == "answered":
            graph.ask_answer(self["id"], {}, "the manager")


def manager(ask):
    """Approves the PO; on a card takes the first option."""
    if ask["kind"] in ("po", "director"):
        return {"approve": True}
    if ask["kind"] == "reapprove":
        return {"approve": True, "decisions": {}}
    return {"option": ask["card"]["options_full"][0]["id"]}


class Engine:
    """One Dapr app: instances with their histories, activities run in this thread, virtual timers."""

    def __init__(self, store, answer=manager, patched=lambda name: True):
        self.registry = workflow.rt._WorkflowRuntime__worker._registry
        self.store, self.answer, self.patched = store, answer, patched
        self.now = datetime(2026, 1, 1)
        self.history, self.new, self.parent, self.out = {}, defaultdict(deque), {}, {}
        self.timers, self.steps, self.ran = [], [], []
        self.before_activity = lambda name, inp: None

    def start(self, name, instance, inp, parent=None):
        self.history[instance] = []
        self.parent[instance] = parent
        self.new[instance].append(ph.new_execution_started_event(name, instance, json.dumps(inp)))

    def run(self):
        while any(self.new.values()) or self._answers() or self._timer():
            for inst in [i for i, q in self.new.items() if q]:
                self._advance(inst)
        return self.out

    def _answers(self):
        said = False
        for ask in list(self.store.asks.values()):
            if ask["status"] == "open" and (ans := self.answer(ask)) is not None:
                ask["status"], said = "answered", True
                self.new[ask["instance"]].append(ph.new_event_raised_event(ask["event"].upper(), json.dumps(ans)))
        return said

    def _timer(self):
        self.timers = [t for t in self.timers if t[1] not in self.out]
        if not self.timers:
            return False
        self.timers.sort(key=lambda t: t[0])
        at, inst, tid = self.timers.pop(0)
        time.sleep(min(max((at - self.now).total_seconds(), 0), config.WEEK_S))
        self.now = max(self.now, at)
        self.new[inst].append(ph.new_timer_fired_event(tid, at))
        return True

    def _advance(self, inst):
        began = ph.new_workflow_started_event(self.now)
        events = [began, *self.new[inst]]
        self.new[inst].clear()
        old = self.history[inst]
        known = dt._RuntimeOrchestrationContext._is_patched
        with mock.patch.object(  # `patched` says which changes this code has: False is an older version of it
            dt._RuntimeOrchestrationContext, "_is_patched", lambda ctx, name: self.patched(name) and known(ctx, name)
        ):
            res = dt._OrchestrationExecutor(self.registry, logging.getLogger("sim")).execute(inst, old, events)
        began.workflowStarted.version.patches.extend(res.patches or [])
        self.steps.append((inst, list(old), events, res.actions, res.encoded_custom_status))
        old.extend(events)
        for a in res.actions:
            self._act(inst, a)

    def _act(self, inst, a):
        kind = a.WhichOneof("workflowActionType")
        if kind == "scheduleTask":
            name, raw = a.scheduleTask.name, a.scheduleTask.input.value
            self.history[inst].append(ph.new_task_scheduled_event(a.id, name, raw))
            self.new[inst].append(self._activity(a.id, name, json.loads(raw)))
        elif kind == "createTimer":
            self.history[inst].append(ph.new_timer_created_event(a.id, a.createTimer.fireAt))
            if not ph.is_optional_timer_action(a):  # an open-ended wait for an answer
                self.timers.append((a.createTimer.fireAt.ToDatetime(), inst, a.id))
        elif kind == "createChildWorkflow":
            c = a.createChildWorkflow
            self.history[inst].append(ph.new_child_workflow_created_event(a.id, c.name, c.instanceId, c.input.value))
            self.start(c.name, c.instanceId, json.loads(c.input.value), (inst, a.id))
        elif kind == "completeWorkflow":
            self._complete(inst, a.completeWorkflow)

    def _complete(self, inst, done):
        if done.workflowStatus == pb.ORCHESTRATION_STATUS_CONTINUED_AS_NEW:
            name = next(e.executionStarted.name for e in self.history[inst] if e.HasField("executionStarted"))
            self.timers = [t for t in self.timers if t[1] != inst]
            self.start(name, inst, json.loads(done.result.value), self.parent[inst])
            return
        if done.workflowStatus != pb.ORCHESTRATION_STATUS_COMPLETED:
            raise AssertionError(f"{inst}: {done.failureDetails.errorType} {done.failureDetails.errorMessage}")
        self.out[inst] = json.loads(done.result.value)
        if self.parent[inst]:
            up, tid = self.parent[inst]
            self.new[up].append(ph.new_child_workflow_completed_event(tid, done.result.value))

    def _activity(self, tid, name, inp):
        self.before_activity(name, inp)
        self.ran.append((name, inp.get("line"), inp.get("instance")))
        out = self.registry.get_activity(name)(None, inp)
        return ph.new_task_completed_event(tid, json.dumps(out))


def _no_sidecar(*a, **k):
    raise ConnectionError("no sidecar in this test")


class SupplierLine:
    """The supplier behind the app's own HTTP client: a refusal is the error the app catches, not the test client's."""

    def __init__(self, client):
        self.client = client

    def request(self, method, url, **more):
        r = self.client.request(method, url, **more)
        return httpx.Response(
            r.status_code, headers=r.headers, content=r.content, request=httpx.Request(method, f"http://supplier{url}")
        )


def world(
    monkeypatch, run, lines=LINES, cfg=None, changes=(), mode="look_again", engine=None, supplier=None, store=None
):
    """A run of `mode` on a few BOM lines, ready to go: (engine, store, run the PO)."""
    keep = [b for b in bom.BOM if b.line in lines]
    monkeypatch.setattr(config, "TIME_SCALE", 1000.0)
    monkeypatch.setattr(config, "WEEK_S", 0.02)
    whole = list(bom.BOM)
    client = TestClient(distributor.app)
    client.post("/admin/world", json={"world": run, "cfg": cfg or {}})
    monkeypatch.setattr(bom, "BOM", bom.BOM)  # put back after the test
    bom.BOM[:] = keep
    monkeypatch.setattr(supplier, "http", lambda: SupplierLine(client))
    monkeypatch.setattr("dapr.clients.DaprClient", _no_sidecar)  # the acknowledgements are then read by asking
    store = store or Graph()
    store.patch(monkeypatch)
    eng = Engine(store, **(engine or {}))
    folder = config.RUNS / run
    folder.mkdir(parents=True, exist_ok=True)
    inst = f"{run}-120000"
    (folder / f"live-{inst}").touch()

    def go():
        try:
            base = {"run": run, "po": f"PO-{run}", "world": run, "mode": mode, "kills": [], "pauses": []}
            eng.start("purchase_run", inst, {**base, "guard": mode == "look_again"})
            return eng.run()[inst]
        finally:
            bom.BOM[:] = whole

    def change_supplier(more=changes):
        client.post("/admin/change", json={"world": run, "changes": list(more)})

    def orders():
        return client.get("/orders", params={"po": f"PO-{run}"}, headers={"X-World": run}).json()["orders"]

    eng.change, eng.orders, eng.instance = change_supplier, orders, inst
    eng.records = lambda: trace.read(run)
    return eng, store, go
