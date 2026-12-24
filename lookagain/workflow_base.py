"""What every workflow of the run shares: the Dapr runtime, the versions an instance may be on, the
live status and the wait for a person's answer.

Workflow code is replayed by Dapr from the start after every step, so it must take the same path
each time: no clock, no random numbers, no reads of its own. Recorded histories name the
workflows, activities and events, in order: never rename or reorder one; new steps go behind a patch.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Generator
from datetime import timedelta
from typing import Any, TypeVar

import dapr.ext.workflow as wf
from dapr.ext.workflow._durabletask import worker as dapr_worker
from dapr.ext.workflow._durabletask.internal import protos as pb
from dapr.ext.workflow._durabletask.task import Task

from . import activities as A
from . import config, rules, settings, trace
from .activities_cards import ask_housekeeping, unknown_card
from .activities_order import place_order

T = TypeVar("T")
Steps = Generator[Any, Any, T]  # a workflow, or a part of one: yields Dapr tasks, is sent their results

rt = wf.WorkflowRuntime(maximum_concurrent_activity_work_items=32)
for fn in A.ALL:
    rt.register_activity(fn, name=fn.__name__)

# Dapr's SDK (1.19.0) sets aside whatever reaches a paused workflow, until Resume. Set aside, the engine's word that
# a step has started leaves that step looking new: it is started again, and the run fails after Resume. A second
# pause set aside comes back in the middle of Resume, which then never ends. Neither moves the workflow on, so both
# are taken at once. Look at this again when the SDK's version changes (tests/test_pause.py).
TAKEN_WHILE_PAUSED = ("taskScheduled", "timerCreated", "childWorkflowInstanceCreated", "executionSuspended")
_set_aside = dapr_worker._is_suspendable
dapr_worker._is_suspendable = lambda e: e.WhichOneof("eventType") not in TAKEN_WHILE_PAUSED and _set_aside(e)

# To the same SDK a Resume that finds nothing paused is an event it does not know, and the run fails. One press can
# send two: the console and the worker both see the stop sign go, and a call that got no answer is made again.
_executor = dapr_worker._OrchestrationExecutor
_take = _executor.process_event


def _take_event(self: dapr_worker._OrchestrationExecutor, ctx: object, event: pb.HistoryEvent) -> None:
    if self._is_suspended or event.WhichOneof("eventType") != "executionResumed":
        _take(self, ctx, event)  # pyright: ignore[reportArgumentType]


_executor.process_event = _take_event

W = TypeVar("W", bound=Callable[..., Generator[Any, Any, Any]])


def workflow(name: str) -> Callable[[W], W]:
    """Registers a workflow under the name recorded histories know it by."""

    def register(fn: W) -> W:
        rt.register_workflow(fn, name=name)
        return fn

    return register


# Reads that change nothing may be retried by Dapr itself. Orders, approvals and anything that
# writes are never retried this way: place_order looks an unanswered order up first.
SAFE_READ = wf.RetryPolicy(
    first_retry_interval=timedelta(seconds=1),
    max_number_of_attempts=3,
    backoff_coefficient=2.0,
    max_retry_interval=timedelta(seconds=8),
)

# shortcut: LA_WORKFLOW_VERSION=1 runs the code from before the retry policy was added, kept because recorded
# histories need its branches. A recorded run starts on it, is killed, and resumes on the current code: Dapr
# keeps that instance on the old path.
OLD_CODE = settings.find("LA_WORKFLOW_VERSION") == "1"
# full-cost: each line is ordered at the offer rule 7 picks, with that supplier's minimum order
# status-after-answer: a part that ended while the manager was answering is asked about again
FEATURES = ("escalation", "approval-package", "clear-to-build", "full-cost", "status-after-answer")

MANAGER, DIRECTOR = "purchasing manager", "operations director"

_kept_seen: set[tuple] = set()
_versions_seen: set[tuple] = set()


class Flow:
    """One workflow instance: its Dapr context, the input every step gets, and the versions it is on.

    The versions are checked before the first step: a patch first checked after a pause and a resume
    makes Dapr's replay disagree with the history ("Patch mismatch") and the instance stalls."""

    def __init__(self, ctx: wf.DaprWorkflowContext, inp: dict) -> None:
        self.ctx, self.inp, self.id = ctx, inp, ctx.instance_id
        self.base: dict = {k: inp.get(k) for k in ("run", "po", "world", "mode", "kills", "pauses", "guard")}
        self.base["instance"] = self.id
        self.retry, self.crew = self._read()
        self.feats = self._features()

    def _read(self) -> tuple[wf.RetryPolicy | None, bool]:
        """The retry policy for a read, only for instances started after it was added (Dapr versioning:
        ctx.is_patched is False for an instance whose history was recorded without it, so an instance
        that started before keeps replaying the steps it already recorded). The same goes for the
        crew's tasks (`crew-tasks`): a match batch per activity, and a card for an acknowledgement
        above its approval."""
        on = False if OLD_CODE else self.ctx.is_patched("retry-safe-reads")
        crew = False if OLD_CODE else self.ctx.is_patched("crew-tasks")
        code = "old" if OLD_CODE else "current"
        self._version("retry-safe-reads", {"patched": on, "crew_tasks": crew, "code": code})
        return (SAFE_READ if on else None), crew

    def _features(self) -> dict[str, bool]:
        """The workflow features added after the first recorded runs, each a Dapr workflow patch: an
        instance that started before one was added keeps replaying its old path, a new one takes it."""
        f = {name: (False if OLD_CODE else self.ctx.is_patched(name)) for name in FEATURES}
        self._version("features", f)
        return f

    def _version(self, name: str, facts: dict) -> None:
        """Once per instance and worker boot: which path it took."""
        key = (self.id, trace.BOOT, name)
        if key not in _versions_seen:
            _versions_seen.add(key)
            trace.emit(self.base["run"], self.id, "version", name, **facts, replaying=self.ctx.is_replaying)

    def act(self, activity: Callable[..., dict], **more: object) -> Task:
        """One activity, with what every step gets and `more`."""
        return self.ctx.call_activity(activity, input={**self.base, **more})

    def note(self, step: str, res: dict, line: int | None = None) -> None:
        """When Dapr replays a step that finished under an earlier worker boot, it is kept
        progress: record it once ('replayed, not executed')."""
        if isinstance(res, dict) and res.get("boot") and res["boot"] != trace.BOOT and self.ctx.is_replaying:
            key = (self.id, step, line, trace.BOOT)
            if key not in _kept_seen:
                _kept_seen.add(key)
                trace.emit(self.inp["run"], self.id, "kept", step, line=line, from_boot=res["boot"])

    def status(self, **kw: object) -> None:
        set_status(self.ctx, **kw)

    def wait(self, event: str, escalate: str | None = None, line: int | None = None) -> Steps[dict | None]:
        """Wait for a person: a reminder, then give up after EXPIRE_AFTER_S (scaled) and mark the
        question expired. Returns the answer, or None when it expired. With escalate (the role
        asked), a question still open at ESCALATE_AFTER_S goes to that role's deputy first (rule 8):
        three durable timers, each surviving a crash, and one external event that any of them races."""
        ctx, ask_id, waited = self.ctx, f"{self.id}:{event}", config.REMIND_AFTER_S
        ev = ctx.wait_for_external_event(event)
        if (yield from self._answered(ev, waited)):
            return ev.get_result()
        yield self.act(ask_housekeeping, what="remind", event=event, line=line)
        if escalate:
            if (yield from self._answered(ev, config.ESCALATE_AFTER_S - waited)):
                return ev.get_result()
            to = {"to": rules.AUTHORITY["deputy"].get(escalate, escalate), "from": escalate}
            yield self.act(ask_housekeeping, what="escalate", event=event, line=line, ask_id=ask_id, **to)
            waited = config.ESCALATE_AFTER_S
        if (yield from self._answered(ev, config.EXPIRE_AFTER_S - waited)):
            return ev.get_result()
        yield self.act(ask_housekeeping, what="expire", event=event, ask_id=ask_id)
        return None

    def _answered(self, ev: Task, seconds: float) -> Steps[bool]:
        """True when the answer came within this time (a person's time, scaled)."""
        timer = self.ctx.create_timer(timedelta(seconds=config.human(seconds)))
        return (yield wf.when_any([ev, timer])) is ev

    def countersigned(self, line: int, choice: dict, signed: list[str]) -> Steps[str | None]:
        """Rule 8: an answer that costs this much more needs the operations director's signature too.
        Returns None once it is there (added to `signed`), else how the question ended."""
        card = {"line": line, "choice": choice["text"], "extra_usd": choice["extra_usd"], "answered_by": signed[0]}
        event = "director_line"
        yield self.act(A.request_approval, event=event, kind="director", lines=[line], level="director", card=card)
        co = yield from self.wait(event, escalate=DIRECTOR, line=line)
        if not co:
            return "expired"
        if not co.get("approve"):
            return "not countersigned"
        signed.append(co.get("by") or DIRECTOR)
        return None

    def check_with_supplier(self, order: dict, check: bool, res: dict) -> Steps[dict]:
        """An order that got no answer and was not found: one card to the manager (ask the supplier), a
        reminder, the deputy, expiry, like every question. Then place_order again with the answer. A
        resend that gets no answer again asks again, up to three times. `order`: line, dist, qty, price."""
        for attempt in range(3):
            ev = f"unknown_{order['line']}_{order['dist']}_{attempt}"
            yield self.act(unknown_card, **order, event=ev, what="order")
            ans = yield from self.wait(ev, escalate=MANAGER, line=order["line"])
            if ans is None:
                return {**res, "how": "unknown_expired"}
            res = yield self.act(place_order, **order, check=check, after_check=ans["option"], confirmation=ev)
            if res["how"] != "unknown":
                break
        return res


def set_status(ctx: wf.DaprWorkflowContext, **kw: object) -> None:
    """The run's live status as JSON on the Dapr instance (Diagrid shows it; target.status reads it)."""
    ctx.set_custom_status(json.dumps(kw, default=str))
