"""The harness without services: a stand-in engine and worker, the real supplier app, and what a run writes down."""

import json
from types import SimpleNamespace

import grpc
import httpx
import pytest
from fastapi.testclient import TestClient

from lookagain import (
    config,
    distributor,
    graph,
    harness,
    harness_options,
    harness_result,
    harness_run,
    machine,
    model,
    safety,
    settings,
    target,
    trace,
    workflow,
)
from lookagain.version import code_version


class Process:
    """A worker process that dies when told to."""

    def __init__(self):
        self.returncode = None

    def poll(self):
        return self.returncode

    def kill(self):
        self.returncode = -9

    def wait(self, timeout=None):
        return self.returncode


class Worker:
    def __init__(self, run, first_env=None, env=None):
        self.run, self.env, self.starts = run, env or {}, 0

    def start(self):
        self.starts += 1
        self.process = Process()
        return f"boot{self.starts}"

    def stop(self):
        self.process.returncode = 0


class Engine:
    """Runs until `end` says so; each status read is one look by the harness."""

    def __init__(self, end):
        self.end, self.looks, self.status = end, 0, "RUNNING"

    def schedule_new_workflow(self, name, input, instance_id):
        self.input, self.iid = input, instance_id

    def get_workflow_state(self, instance, fetch_payloads):
        self.looks += 1
        self.status = self.end(self) or self.status
        return SimpleNamespace(
            runtime_status=SimpleNamespace(name=self.status),
            serialized_output='{"asked_lines": []}',
            failure_details=None,
            serialized_custom_status=None,
        )

    def get_workflow_history(self, instance):
        return [1, 2, 3]

    def terminate_workflow(self, instance):
        pass

    def close(self):
        pass


@pytest.fixture
def stage(monkeypatch):
    """Everything around the harness that needs a service, stood in for. Returns a way to set the engine."""
    supplier = TestClient(distributor.app, base_url=config.DIST_URL)
    monkeypatch.setattr(httpx, "get", lambda url, params=None, timeout=None: supplier.get(url, params=params))
    monkeypatch.setattr(httpx, "post", lambda url, json=None, timeout=None: supplier.post(url, json=json))
    monkeypatch.setattr(harness, "Worker", Worker)
    monkeypatch.setattr(harness_run, "LOOK_EVERY_S", 0.001)
    monkeypatch.setattr(graph, "setup", lambda: None)
    monkeypatch.setattr(graph, "wipe_po", lambda po: None)
    monkeypatch.setattr(graph, "asks_open", lambda po=None: [])
    monkeypatch.setattr(safety, "_instances", lambda run, statuses=(): [])
    monkeypatch.setattr(machine, "services", lambda: {"dapr": "1", "relate": "1", "nasiko": None, "rulegate": "1"})
    monkeypatch.setattr(trace, "_ENDPOINT", None)
    monkeypatch.delenv("LA_MODEL", raising=False)

    def engine(end):
        e = Engine(end)
        monkeypatch.setattr(target, "client", lambda: e)
        return e

    return engine


def crash_then_finish(e):
    """Die at the kill point on the second look, finish a few looks after the restart."""
    worker = harness._started[e.input["run"]][0]
    if e.looks == 2:
        worker.process.kill()
    return "COMPLETED" if worker.starts == 2 and e.looks > 6 else None


def test_a_run_records_what_it_was_made_with_and_when(stage):
    stage(crash_then_finish)
    r = harness.run_one("look_again", "h-stamp")
    saved = json.loads((config.RUNS / "h-stamp" / "result.json").read_text())
    assert {k: saved[k] for k in ("commit", "dirty")} == code_version() and saved[
        "schema_version"
    ] == machine.RESULT_SCHEMA
    assert {"os", "python", "cpu_count", "load_1m", "under_load"} <= set(saved["machine"])
    assert saved["model"] == "stand-in" and saved["prompt"]["version"] and saved["prompt"]["hashes"]
    assert set(saved["tree"]) == {"lookagain", "policy"} and saved["services"]["dapr"] == "1"
    assert saved["started"].endswith("Z") and saved["ended"] >= saved["started"]
    assert {"asked", "worker_ready", "first_step", "first_step_after_s"} <= set(saved["timeline"])
    first = trace.read("h-stamp")[0]
    assert (first["kind"], first["name"], first["commit"]) == ("run", "start", code_version()["commit"])
    assert r["foreign_workers"] == []  # the harness's own record is not another worker's


def test_the_crash_the_world_change_and_the_restart_are_noted_in_order(stage):
    stage(crash_then_finish)
    r = harness.run_one("look_again", "h-crash")
    assert [e["what"] for e in r["events"]] == ["start", "crash", "world_changed", "restart", "finished"]
    assert r["boots"] == ["boot1", "boot2"] and r["status"] == "COMPLETED"


def test_a_run_that_finished_but_did_no_work_is_not_a_pass(stage):
    stage(crash_then_finish)
    assert harness.run_one("look_again", "h-empty")["verdict"] == "FAIL"


def test_another_batchs_worker_and_another_attempts_instance_are_found_in_the_trace(stage, monkeypatch):
    """Work by a worker this run did not start, and work on an instance it did not start. The records of its own
    workers, of the harness and of the console are neither."""

    def end(e):
        if e.looks == 1:
            run = e.input["run"]
            for boot, instance, kind in (
                ("boot1", e.iid, "step"),
                ("boot1", f"{e.iid}-L131", "tool"),
                ("the-console", e.iid, "console"),
                ("left-over", f"{e.iid}-L131", "tool"),
                ("boot1", f"{run}-000000", "step"),
            ):
                monkeypatch.setattr(trace, "BOOT", boot)
                trace.emit(run, instance, kind, "place_order")
        return crash_then_finish(e)

    stage(end)
    r = harness.run_one("look_again", "h-foreign")
    assert r["foreign_workers"] == ["left-over"] and r["stale_instances"] == ["h-foreign-000000"]


@pytest.mark.parametrize(
    ("change", "want"),
    [
        ({}, "PASS"),
        ({"status": "STALLED"}, "FAIL"),
        ({"status": "FAILED"}, "FAIL"),
        ({"foreign_workers": ["x"]}, "FAIL"),
        ({"stale_instances": ["x"]}, "FAIL"),
        ({"stand_in_answers": 1}, "FAIL"),
        ({"replay_check": {"ok": False}}, "FAIL"),
        ({"replay_check": None}, "FAIL"),
    ],
)
def test_the_verdict_follows_the_runs_own_record(change, want):
    clean = {"status": "COMPLETED", "foreign_workers": [], "stale_instances": [], "replay_check": {"ok": True}}
    assert harness_result.verdict(clean | change) == want


def test_the_times_a_model_service_said_wait_are_counted_from_its_requests(monkeypatch):
    monkeypatch.setattr(harness_result.trace, "export_report", lambda run: {})
    asked = [("model_request", 429), ("model_request", 200), ("model_request", 429), ("model", None), ("tool", 429)]
    tr = [{"kind": kind, "name": "read_ack", "http_status": status} for kind, status in asked]
    assert harness_result._trouble("r", tr)["model_rate_limits"] == 2


def test_approvals_can_run_out_by_the_clock_while_the_worker_is_down(stage, monkeypatch):
    slept = []
    now = harness_run.time.time()
    monkeypatch.setattr(graph, "run", lambda q, **k: [{"n": 161, "last": now + 40}])
    monkeypatch.setattr(harness_run.time, "sleep", slept.append)
    stage(crash_then_finish)
    r = harness.run_one("look_again", "h-clock", expire_by_clock=True)
    e = next(e for e in r["events"] if e["what"] == "approvals_expired")
    assert e["simulated"] is False and e["receipts"] == 161 and max(slept) > 35


def test_nothing_starts_when_the_supplier_is_an_old_or_another_program(stage, monkeypatch):
    stage(crash_then_finish)
    monkeypatch.setattr(httpx, "get", lambda url, params=None, timeout=None: httpx.Response(404, json={}))
    with pytest.raises(RuntimeError, match="older supplier"):
        harness.run_one("look_again", "h-old")
    assert not (config.RUNS / "h-old").exists()


def test_a_batch_stopped_from_outside_says_blocked_and_not_run(monkeypatch, capsys):
    calls = []

    def refused(mode, run, **k):
        calls.append(run)
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(harness, "run_one", refused)
    monkeypatch.setattr(harness.sys, "argv", ["harness", "--all"])
    with pytest.raises(SystemExit) as e:
        harness.main()
    rows = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    assert [r["verdict"] for r in rows] == ["BLOCKED"] + ["NOT RUN"] * 7
    assert len(calls) == 1 and "ConnectError" in str(e.value) and "scripts/stack.sh up" in rows[0]["why"]


def test_an_unused_new_option_does_not_change_how_a_run_was_asked_for():
    plain = harness_options.Options().asked("look_again", "r")
    assert (
        "expire_by_clock" not in plain
        and harness_options.Options(expire_by_clock=True).asked("m", "r")["expire_by_clock"]
    )
    assert not set(plain) & set(harness_options.NOT_PART_OF_THE_RUN)


def test_a_busy_machine_is_said_and_marked(monkeypatch, capsys):
    monkeypatch.setattr(machine.os, "getloadavg", lambda: (99.0, 1, 1))
    monkeypatch.setattr(machine.os, "cpu_count", lambda: 8)
    assert machine.warn_if_busy() and machine.computer()["under_load"]
    assert "machine_busy" in capsys.readouterr().err


@pytest.mark.parametrize(("said", "want"), [({"connectedWorkers": 1}, True), ({}, False), (None, False)])
def test_a_worker_is_up_only_once_the_sidecar_lists_it(monkeypatch, said, want):
    """A sidecar that lost its workers answers every question and never hands out work again."""
    answer = httpx.Response(200, json={"id": "look-again", "workflows": said})
    monkeypatch.delenv("DAPR_GRPC_ENDPOINT", raising=False)
    monkeypatch.setattr(httpx, "get", lambda *a, **k: answer)
    assert target.lists_a_worker(wait_s=0) is want


def test_a_worker_the_sidecar_does_not_list_ends_and_names_the_way_out(monkeypatch, capsys):
    monkeypatch.setattr(workflow.model, "check_settings", lambda: None)
    monkeypatch.setattr(workflow.graph, "setup", lambda: None)
    monkeypatch.setattr(workflow.rt, "start", lambda: None)
    monkeypatch.setattr(target, "lists_a_worker", lambda: False)
    with pytest.raises(SystemExit, match="restart-dapr"):
        workflow.main()
    assert "worker up" not in capsys.readouterr().out


def test_why_a_worker_did_not_start_is_in_the_reason(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "RUNS", tmp_path)
    (tmp_path / "w").mkdir()
    script = tmp_path / "py"
    script.write_text("#!/bin/sh\necho first line\necho the sentence that helps\nexit 1\n")
    script.chmod(0o755)
    monkeypatch.setattr(harness, "PY", str(script))
    with pytest.raises(RuntimeError) as e:
        harness.Worker("w").start()
    assert harness.why_blocked(e.value) == "worker failed to start: the sentence that helps"
    assert issubclass(grpc.RpcError, harness.BLOCKED_BY)  # the engine going away is a reason, not a crash


def test_every_model_named_is_asked_before_a_run(monkeypatch):
    for name in settings.MODEL_SETTINGS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LA_MODEL_READ_ACK", "gemini-other")
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setattr(harness, "_model_ok", [])
    asked = []
    monkeypatch.setattr(
        model, "match_lines", lambda lines, name=None: (asked.append(name), ({}, {"fallback": True}))[1]
    )
    with pytest.raises(RuntimeError, match="did not answer"):
        harness.model_reachable()
    assert asked == ["gemini-other"]


def test_a_worker_gets_the_settings_as_they_are_when_it_starts(monkeypatch, tmp_path):
    given = {}

    def popen(argv, env, **k):
        given.update(env)
        raise InterruptedError

    monkeypatch.setattr(harness.subprocess, "Popen", popen)
    monkeypatch.setattr(config, "RUNS", tmp_path)
    (tmp_path / "w").mkdir()
    monkeypatch.setenv("LA_MODEL_ASK_CARD", "gemini-x")
    settings.without_a_model()
    with pytest.raises(InterruptedError):
        harness.Worker("w").start()
    assert given and not set(settings.MODEL_SETTINGS) & given.keys()


def test_another_model_for_one_job_is_another_run(monkeypatch):
    before = harness_options.fingerprint({}, code=False)
    monkeypatch.setenv("LA_MODEL_REPLAN", "gemini-other")
    assert harness_options.fingerprint({}, code=False) != before
