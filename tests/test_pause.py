"""Stop pauses the workflow in Dapr. What reaches it during the pause must start nothing, and Resume must go on from
there. Every turn is a new executor from Dapr's SDK that replays the whole history, as a new worker does after a kill."""

import logging
import signal
from datetime import datetime, timedelta

import pytest
from dapr.ext.workflow._durabletask import task, worker
from dapr.ext.workflow._durabletask.internal import helpers as ph
from dapr.ext.workflow._durabletask.internal import protos as pb

from lookagain import workflow_base

PAUSE = pb.HistoryEvent(eventId=-1, executionSuspended=pb.ExecutionSuspendedEvent())
RESUME = pb.HistoryEvent(eventId=-1, executionResumed=pb.ExecutionResumedEvent())
BEGIN = [ph.new_workflow_started_event(datetime(2026, 1, 1)), ph.new_execution_started_event("flow", "i", None)]


@pytest.fixture(autouse=True)
def not_for_ever():
    """Without the rule under test, Resume starts the last step again without end."""

    def stop(*_):
        pytest.fail("the workflow never came to rest")  # not an Exception, which the SDK would catch

    before = signal.signal(signal.SIGALRM, stop)
    signal.alarm(10)
    yield
    signal.alarm(0)
    signal.signal(signal.SIGALRM, before)


def card(ctx, inp): ...


def order(ctx, inp): ...


def line(ctx, inp): ...


def flow(ctx, inp):
    """The kinds of step the purchase run has: activities, an open wait against a timer, a child workflow."""
    yield ctx.call_activity(card)
    answer = ctx.wait_for_external_event("answer")
    yield task.when_any([answer, ctx.create_timer(timedelta(seconds=9))])
    yield task.when_all([ctx.call_activity(order), ctx.call_activity(order)])
    yield ctx.call_sub_orchestrator(line)
    yield ctx.create_timer(timedelta(seconds=9))
    yield ctx.call_activity(order)


# what ends each step, in the order it happens; steps 1 to 8, the open wait is step 2
ENDS = [
    ph.new_task_completed_event(1, "1"),
    ph.new_event_raised_event("answer", '"yes"'),
    ph.new_task_completed_event(4, "1"),
    ph.new_task_completed_event(5, "1"),
    ph.new_child_workflow_completed_event(6, "1"),
    ph.new_timer_fired_event(7, datetime(2026, 1, 2)),
    ph.new_task_completed_event(8, "1"),
]


class Engine:
    """The part of Dapr that keeps the history and starts what it is asked to start."""

    def __init__(self, history=()):
        self.registry = worker._Registry()
        for f in (flow, line):
            self.registry.add_orchestrator(f)
        self.history, self.started, self.ended = list(history), [], None

    def turn(self, *new):
        """New events reach the workflow; returns the steps it starts."""
        out = worker._OrchestrationExecutor(self.registry, logging.getLogger("dapr")).execute("i", self.history, new)
        self.history += new
        now = []
        for a in out.actions:
            kind = a.WhichOneof("workflowActionType")
            if kind == "completeWorkflow":
                self.ended = a.completeWorkflow
                continue
            now.append(a.id)
            if kind == "createTimer":
                self.history.append(ph.new_timer_created_event(a.id, a.createTimer.fireAt))
            elif kind == "scheduleTask":
                self.history.append(ph.new_task_scheduled_event(a.id, a.scheduleTask.name))
            else:
                self.history.append(ph.new_child_workflow_created_event(a.id, "line", "i-L", None))
        self.started += now
        return now


def other():
    """Something that has nothing to do with the step the run waits for."""
    return ph.new_event_raised_event("other", "1")


@pytest.mark.parametrize("resumes", [1, 2, 3])
@pytest.mark.parametrize("pauses", [1, 2, 3])
@pytest.mark.parametrize("at", range(len(ENDS)))
@pytest.mark.parametrize("lands", ["with the end of a step", "before it", "after it"])
def test_a_pause_starts_nothing_and_resume_starts_each_step_once(at, lands, pauses, resumes):
    engine = Engine()
    engine.turn(*BEGIN)
    for end in ENDS[:at]:
        engine.turn(end)
    if lands == "with the end of a step":
        engine.turn(ENDS[at], PAUSE)
    elif lands == "after it":
        engine.turn(ENDS[at])
        engine.turn(PAUSE)
    else:
        engine.turn(PAUSE)
        assert engine.turn(ENDS[at]) == []
    for _ in range(pauses - 1):
        assert engine.turn(other()) == [] and engine.turn(PAUSE) == []
    assert engine.turn(other()) == []  # a new worker reads the same history and starts nothing either
    for _ in range(resumes):
        if engine.ended is None:
            engine.turn(RESUME)
    for end in ENDS[at + 1 :]:
        engine.turn(end)
    assert engine.started == [1, 2, 3, 4, 5, 6, 7, 8]
    assert engine.ended.workflowStatus == pb.ORCHESTRATION_STATUS_COMPLETED


def test_a_step_that_ends_during_the_pause_is_followed_by_the_next_only_after_resume():
    engine = Engine()
    engine.turn(*BEGIN)
    engine.turn(PAUSE)
    assert engine.turn(ENDS[0]) == []
    assert engine.turn(RESUME) == [2, 3]


@pytest.mark.parametrize("at", range(len(ENDS)))
@pytest.mark.parametrize(
    "arrive",
    [
        [[RESUME]],  # nothing was ever paused
        [[RESUME, RESUME]],
        [[PAUSE, RESUME, RESUME]],  # all in one turn
        [[PAUSE], [RESUME, RESUME]],
        [[PAUSE, PAUSE], [RESUME], [RESUME], [RESUME]],
        [[PAUSE], [RESUME], [PAUSE], [RESUME, RESUME]],  # Stop pressed again between them
        [[RESUME, PAUSE], [RESUME]],
    ],
    ids=["no pause", "no pause, two", "one turn", "two at once", "two pauses, three", "a pause between", "too early"],
)
def test_no_number_of_resumes_fails_a_run(at, arrive):
    engine = Engine()
    engine.turn(*BEGIN)
    for end in ENDS[:at]:
        engine.turn(end)
    for events in arrive:
        assert engine.turn(*events) == [] and engine.ended is None
    for end in ENDS[at:]:
        engine.turn(end)
        if engine.ended is None:
            assert engine.turn(RESUME) == []  # one that comes late
    assert engine.started == [1, 2, 3, 4, 5, 6, 7, 8]
    assert engine.ended.workflowStatus == pb.ORCHESTRATION_STATUS_COMPLETED


def test_after_more_resumes_than_pauses_the_next_stop_still_holds():
    engine = Engine()
    engine.turn(*BEGIN)
    engine.turn(PAUSE)
    engine.turn(RESUME)
    engine.turn(RESUME)
    engine.turn(PAUSE)
    assert engine.turn(ENDS[0]) == []
    assert engine.turn(RESUME) == [2, 3]


def test_a_run_whose_history_has_no_open_wait_goes_on_after_a_pause():
    """Recorded before the SDK gave an open wait a step number of its own: its timer is step 2, not 3."""
    began = [*BEGIN, ph.new_task_scheduled_event(1, "card"), ENDS[0], PAUSE]
    engine = Engine([*began, ph.new_timer_created_event(2, datetime(2026, 1, 1, 0, 0, 9))])
    assert engine.turn(other()) == [] and engine.turn(PAUSE) == []
    engine.turn(RESUME)
    assert engine.turn(ENDS[1]) == [3, 4] and engine.ended is None


def test_only_what_does_not_move_the_workflow_on_is_taken_while_paused():
    taken = {e.WhichOneof("eventType") for e in (*ENDS, *BEGIN, PAUSE, RESUME) if not worker._is_suspendable(e)}
    assert taken == {"executionSuspended", "executionResumed"}
    assert workflow_base.TAKEN_WHILE_PAUSED[-1] == "executionSuspended"
