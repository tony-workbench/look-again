"""The run's own record: which code and kind of run wrote it, what did not reach Nasiko and why, and the
sums over it. Old recorded traces must still check out."""

import json
from pathlib import Path

import httpx
import pytest

from lookagain import config, trace, version

RECORDED = Path(__file__).resolve().parents[1] / "runs" / "s0-look_again" / "trace.jsonl"


@pytest.fixture
def sender(monkeypatch, tmp_path):
    """Nasiko's trace store, answering with the codes given (or an error)."""
    monkeypatch.setattr(config, "RUNS", tmp_path)
    monkeypatch.setattr(trace, "_ENDPOINT", "http://nasiko.test/v1/traces")
    monkeypatch.setattr(trace, "_failures", trace.Counter())
    monkeypatch.setattr(trace, "_queue", [])
    monkeypatch.setattr(trace, "_runs_here", set())
    got = []

    def answers(*steps):
        left = iter(steps)

        def post(url, json, headers, timeout):
            got.append(json)
            step = next(left)
            if isinstance(step, Exception):
                raise step
            return httpx.Response(step, request=httpx.Request("POST", url))

        monkeypatch.setattr(trace.httpx, "post", post)
        return got

    return answers


def attributes(span):
    return {a["key"]: next(iter(a["value"].values())) for a in span["attributes"]}


def test_a_record_says_which_code_and_which_kind_of_run_wrote_it(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "RUNS", tmp_path)
    monkeypatch.setenv("LA_RUN_TYPE", "fault")
    sp = trace.emit("r", "r-1", "step", "finish")
    commit = version.code_version()["commit"]
    assert sp["run_type"] == "fault" and (commit is None or sp["commit"] == commit[:12])
    assert attributes(trace.otlp_span(sp))["look_again.run_type"] == "fault"


@pytest.mark.parametrize(("kind", "where"), [("exam", "exam"), ("live", "local")])
def test_an_exam_and_a_run_can_be_told_apart(monkeypatch, kind, where):
    monkeypatch.setenv("LA_RUN_TYPE", kind)
    monkeypatch.delenv("DAPR_GRPC_ENDPOINT", raising=False)
    resource = trace._body([])["resourceSpans"][0]["resource"]
    assert attributes(resource)["deployment.environment"] == where


def test_a_request_sits_under_its_task_and_is_not_priced_twice(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "RUNS", tmp_path)
    task = trace.emit("r", "r-1", "model", "read_ack", line=1, provider="fal", input_tokens=5, output_tokens=2)
    facts = {"started": 100.0, "ended": 102.0, "input_tokens": 5}
    req = trace.emit("r", "r-1", "model_request", "read_ack", line=1, ms=2000, task=task["hash"][:16], **facts)
    up, down = trace.otlp_span(task), trace.otlp_span(req)
    assert down["parentSpanId"] == up["spanId"] and down["startTimeUnixNano"] == str(100 * 10**9)
    assert "gen_ai.usage.input_tokens" in attributes(up)
    assert not any(k.startswith("gen_ai") for k in attributes(down))


def test_what_did_not_arrive_is_counted_by_cause(sender, tmp_path):
    sender(httpx.ConnectError("down"), 503, 400)
    trace._queue.append({"a": 1})
    trace._runs_here.add("r")
    (tmp_path / "r").mkdir()
    assert trace._send_queue() is False and trace.unsent() == 1
    assert trace._send_queue() is False
    assert trace._send_queue() is True and trace.unsent() == 0  # refused for good: not kept
    assert trace.export_failures() == {"ConnectError": 1, "503": 1, "400": 1}
    assert trace.export_report("r") == trace.export_failures()


def test_a_full_queue_drops_the_oldest_and_says_so(sender, monkeypatch):
    monkeypatch.setattr(trace, "KEEP_UNSENT", 2)
    trace._queue += [{"n": 1}, {"n": 2}, {"n": 3}]
    trace._keep_newest()
    assert [x["n"] for x in trace._queue] == [2, 3] and trace.export_failures() == {"queue_full": 1}


def test_the_end_of_a_worker_says_what_is_left(sender, capsys):
    sender(httpx.ConnectError("down"))
    trace._queue.append({"a": 1})
    trace.close()
    row = json.loads(capsys.readouterr().err.splitlines()[-1])
    assert row["event"] == "trace_export_failures" and row["by_cause"] == {"ConnectError": 1, "unsent_at_exit": 1}


def test_token_use_counts_limits_missing_counts_and_time(monkeypatch):
    rows = [
        {"kind": "model", "name": "read_ack", "input_tokens": 10, "output_tokens": 2, "line": 1, "ms": 100},
        {"kind": "model", "name": "read_ack", "input_tokens": None, "calls_without_usage": 1, "line": 2, "ms": 300},
        {"kind": "model", "name": "ask_card", "input_tokens": 9, "output_tokens": 1, "cached_tokens": 4, "line": 3},
        {"kind": "model_request", "name": "read_ack", "http_status": 429},
    ]
    monkeypatch.setattr(trace, "read", lambda run: rows)
    u = trace.token_use("r")
    ack = u["by_action"]["read_ack"]
    assert (ack["calls_without_usage"], ack["rate_limited"], ack["total_ms"], ack["longest_ms"]) == (1, 1, 400, 300)
    assert ack["cached"] is None and u["cached"] == 4 and u["thinking"] is None and u["rate_limited"] == 1


def test_a_runs_shape(monkeypatch):
    def step(kind, start, end):
        return {"kind": kind, "ts": end, "ms": (end - start) * 1000}

    rows = [step("tool", 0, 1), step("tool", 0, 2), step("model", 2, 5), step("model", 3, 6), step("relate", 6, 7)]
    monkeypatch.setattr(trace, "read", lambda run: rows)
    assert trace.run_shape("r") == {
        "seconds": 7,
        "before_first_model_s": 2,
        "model_calls": 2,
        "model_s": 4,
        "steps_in_a_row": 3,
    }


@pytest.mark.skipif(not RECORDED.exists(), reason="the recorded run is not in this checkout")
def test_the_recorded_run_still_checks_out():
    rows = [json.loads(x) for x in RECORDED.read_text().splitlines()]
    before = trace.GENESIS
    for row in rows:
        assert row["prev_hash"] == before and row["hash"] == trace.digest(row)
        before = row["hash"]
        assert trace.otlp_span(row)["spanId"] == row["hash"][:16]
