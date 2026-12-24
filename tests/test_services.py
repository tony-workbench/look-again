"""Checks for the three service integrations (Diagrid, Relate, Nasiko) and the model switch.
No service has to run; the graph is tested against a real Relate in test_core_relate.py."""

import json
import os

import pytest

from lookagain import model, target, trace

# --- Diagrid: the same code on a local sidecar and on Catalyst ---------------------------


def test_target_is_local_without_an_endpoint(monkeypatch):
    monkeypatch.delenv("DAPR_GRPC_ENDPOINT", raising=False)
    assert target.name() == "local"
    assert target.describe() == {"target": "local", "app_id": os.environ.get("DAPR_APP_ID", "look-again")}


def test_target_is_catalyst_for_a_diagrid_endpoint(monkeypatch):
    monkeypatch.setenv("DAPR_GRPC_ENDPOINT", "https://grpc-prj1.cloud.r1.diagrid.io:443")
    monkeypatch.setenv("DAPR_APP_ID", "look-again")
    monkeypatch.setenv("DAPR_API_TOKEN", "not-a-real-token")
    d = target.describe("run-1")
    assert d["target"] == "catalyst" and "prj1" not in json.dumps(d)  # the project host stays out of public files
    assert "run-1" in d["status_command"]
    assert "not-a-real-token" not in json.dumps(d)  # the token never reaches a result file


def test_target_does_not_trust_a_lookalike_host(monkeypatch):
    monkeypatch.setenv("DAPR_GRPC_ENDPOINT", "https://diagrid.io.example.com:443")
    assert target.name() == "remote"


def test_catalyst_record_keeps_only_summary_fields():
    raw = {
        "execution": {"workflowId": "w1", "status": "completed", "input": "{...}", "secretThing": "x"},
        "history": [{"date": "d", "eventType": "TaskScheduled", "metadata": {"name": "place_order"}}],
        "verification": {"eventCount": 3},
    }
    kept = target._keep(raw)
    assert kept["execution"]["workflowId"] == "w1" and "secretThing" not in json.dumps(kept)
    assert kept["history"] == [{"date": "d", "type": "TaskScheduled", "name": "place_order"}]
    assert kept["event_count"] == 3


# --- Nasiko: OTLP spans that tie back to the Diagrid run ----------------------------------


def _span(**kw):
    base = {
        "ts": 1000.0,
        "run": "r",
        "instance": "r-1",
        "boot": "b1",
        "kind": "tool",
        "name": "place_order",
        "line": 123,
        "reason": None,
        "ms": 50.0,
        "status": "ok",
    }
    return {**base, **kw}


def test_trace_id_comes_from_the_instance_id():
    assert trace.trace_id("r-1") == trace.trace_id("r-1") != trace.trace_id("r-2")
    assert len(trace.trace_id("r-1")) == 32


def test_a_span_id_is_the_start_of_the_record_hash_so_a_replayed_span_counts_once():
    """Sent live and again from trace.jsonl after the run, a record is the same span in Nasiko;
    and since the id is its hash, Nasiko's copy witnesses the record's content (nasiko.witness)."""
    a = trace.emit("t-ids", "r-1", "relate", "receipts")
    b = trace.emit("t-ids", "r-1", "relate", "receipts")  # same name, same line, same boot
    assert a["hash"][:16] != b["hash"][:16]
    again = trace.read("t-ids")
    assert [trace.otlp_span(x)["spanId"] for x in again] == [a["hash"][:16], b["hash"][:16]]


def test_nasiko_witness_finds_a_record_edited_added_or_removed_here(monkeypatch, tmp_path):
    import json as _json

    from lookagain import config, nasiko

    monkeypatch.setattr(config, "RUNS", tmp_path)
    run = "t-witness"
    (tmp_path / run).mkdir()
    recs = []
    prev = trace.GENESIS
    for i in range(4):
        t = {
            "ts": float(i),
            "span_id": f"s{i}",
            "run": run,
            "instance": "t-witness-000000",
            "boot": "b",
            "kind": "step",
            "name": "submit_order",
            "line": i + 1,
            "prev_hash": prev,
        }
        t["hash"] = trace.digest(t)
        prev = t["hash"]
        recs.append(t)
    (tmp_path / run / "result.json").write_text(_json.dumps({"instances": ["t-witness-000000"]}))
    kept = {t["hash"][:16]: f"step submit_order line {t['line']}" for t in recs} | {"f" * 16: "worker boot 1 (b)"}

    def fake_fetch(trace_id, tok, wait_s=60):
        spans = {k: {"span_id": k, "name": n} for k, n in kept.items()}
        return {"http_status": 200, "body": {"data": {"trace": {"span_lookup": spans}}}}

    monkeypatch.setattr(nasiko, "fetch", fake_fetch)

    def write(rs):
        (tmp_path / run / "trace.jsonl").write_text("".join(_json.dumps(t) + "\n" for t in rs))

    write(recs)
    assert nasiko.witness(run, tok="x", wait_s=0)["ok"] is True
    edited = [dict(t) for t in recs]
    edited[2]["line"] = 99  # edited, and the chain written again
    prev = trace.GENESIS
    for t in edited:
        t["prev_hash"] = prev
        t["hash"] = trace.digest(t)
        prev = t["hash"]
    write(edited)
    w = nasiko.witness(run, tok="x", wait_s=0)
    assert w["ok"] is False and w["n_not_in_nasiko"] >= 1 and w["n_gone_here"] >= 1
    write(recs[:2] + recs[3:])  # one removed
    assert nasiko.witness(run, tok="x", wait_s=0)["gone_here"] == ["step submit_order line 3"]


def test_retries_and_failures_are_marked_as_errors():
    assert trace.otlp_span(_span())["status"]["code"] == 1
    assert trace.otlp_span(_span(reason="RATE_LIMIT"))["status"]["code"] == 2
    assert trace.otlp_span(_span(reason="TIMEOUT"))["status"]["code"] == 2
    assert trace.otlp_span(_span(status="error:ConnectError"))["status"]["code"] == 2


def test_model_spans_carry_token_counts_but_no_text():
    sp = trace.otlp_span(
        _span(
            kind="model",
            name="ask_card",
            model="gemini-4-hydrogen",
            provider="gemini",
            input_tokens=991,
            output_tokens=658,
            prompt_chars=3000,
            answer_chars=900,
        )
    )
    attrs = {a["key"]: a["value"] for a in sp["attributes"]}
    assert attrs["gen_ai.usage.input_tokens"] == {"intValue": "991"}
    assert attrs["gen_ai.request.model"] == {"stringValue": "gemini-4-hydrogen"}
    assert attrs["session.id"] == {"stringValue": "r-1"}
    assert not any("prompt" in k and "chars" not in k for k in attrs)


def test_a_model_span_answered_by_nasiko_is_not_priced_twice():
    sp = trace.otlp_span(
        _span(
            kind="model",
            name="read_ack",
            provider="nasiko",
            model="gemini-4-hydrogen",
            input_tokens=817,
            output_tokens=392,
            agent="Acknowledgement reader",
        )
    )
    attrs = {a["key"]: a["value"] for a in sp["attributes"]}
    assert not any(k.startswith("gen_ai.usage") or k == "gen_ai.operation.name" for k in attrs)
    assert attrs["look_again.input_tokens"] == {"intValue": "817"}
    other = trace.otlp_span(_span(kind="model", name="read_ack", provider="fal", input_tokens=5, output_tokens=2))
    assert any(a["key"] == "gen_ai.usage.input_tokens" for a in other["attributes"])


def test_prompt_and_answer_text_are_never_exported():
    sp = trace.otlp_span(
        _span(
            kind="model",
            name="ask_card",
            prompt="SECRET-PROMPT",
            answer="SECRET-ANSWER",
            detail="SECRET-DETAIL",
            input_tokens=1,
            output_tokens=1,
        )
    )
    assert "SECRET" not in json.dumps(sp)


def test_spans_hang_under_their_worker_boot():
    sp = trace.otlp_span(_span())
    assert sp["parentSpanId"] == trace._sid("r-1", "boot", "b1")


def test_frame_spans_mark_the_killed_boot_and_end_it_at_the_kill():
    run = "t-frame"
    for ts, boot, inst in [(10.0, "b1", "i-1"), (12.0, "b1", "i-1"), (20.0, "b2", "i-1"), (21.0, "b2", "i-2")]:
        with open(trace.path(run), "a") as f:
            f.write(json.dumps({**_span(ts=ts, boot=boot, instance=inst, run=run), "span_id": f"{boot}{ts}"}) + "\n")
    events = [{"ts": 9.0, "what": "start"}, {"ts": 15.0, "what": "crash"}, {"ts": 18.0, "what": "restart"}]
    out = trace.frame_spans(run, "i-1", ["b1", "b2"], events, "COMPLETED")
    root, b1, b2 = out[:3]
    assert {a["key"]: a["value"] for a in root["attributes"]}["look_again.crashes"] == {"intValue": "1"}
    assert b1["parentSpanId"] == root["spanId"] and b1["status"]["code"] == 2
    assert b1["endTimeUnixNano"] == str(int(15.0 * 1e9))  # the kill, not its last span
    assert b2["status"]["code"] == 1 and len(out) == 3 + 3  # i-2's span stays in i-2's trace
    other = trace.frame_spans(run, "i-2", ["b1", "b2"], events, "TERMINATED")
    assert [s["name"] for s in other[:2]] == ["purchase_run i-2", "worker boot 2 (b2)"]
    assert other[0]["status"]["code"] == 2


def test_post_sends_in_batches_and_reports_failure(monkeypatch):
    import httpx

    sent = []

    class R:
        def __init__(self, ok):
            self.ok, self.status_code = ok, 200 if ok else 503

        def raise_for_status(self):
            if not self.ok:
                raise httpx.HTTPError("down")

    monkeypatch.setattr(trace, "_ENDPOINT", "http://otlp.test/v1/traces")
    monkeypatch.setattr(
        httpx,
        "post",
        lambda url, json, headers, timeout: (
            sent.append(len(json["resourceSpans"][0]["scopeSpans"][0]["spans"])),
            R(len(sent) < 2),
        )[1],
    )
    assert trace.post([trace.otlp_span(_span())] * 450) is False
    assert sent == [200, 200]  # stopped at the failed batch


# --- Nasiko read-back -----------------------------------------------------------------------


def test_nasiko_summary_counts_every_span_once_and_reads_errors_and_tokens():
    from lookagain import nasiko

    spans = {
        "a": {"span_id": "a", "name": "tool place_order line 150", "status_code": "ERROR", "status_message": "TIMEOUT"},
        "b": {
            "span_id": "b",
            "name": "model ask_card line 131",
            "status_code": "OK",
            "input_tokens": 991,
            "output_tokens": 658,
            "model": "gemini-4-hydrogen",
        },
        "c": {"span_id": "c", "name": "worker boot 1 (x) killed", "status_code": "ERROR"},
        "d": {"span_id": "d", "name": "purchase_run r-1", "status_code": "OK"},
    }
    body = {"data": {"trace": {"span_lookup": spans, "spans": [spans["d"]], "project_session_id": "r-1"}}}
    sm = nasiko.summarize(body)
    assert sm["spans"] == 4 and sm["error_spans"] == 2 and sm["tokens"] == {"input": 991, "output": 658}
    assert sm["boots"] == ["worker boot 1 (x) killed"] and sm["models"] == ["gemini-4-hydrogen"]
    assert sm["error_examples"][0] == {"name": "tool place_order line 150", "reason": "TIMEOUT"}
    dup = {"data": {"trace": {"spans": [spans["a"], dict(spans["a"])]}}}
    assert nasiko.summarize(dup)["spans"] == 1


# --- the model: a wrong answer can never change what is ordered ---------------------------


def _real(monkeypatch, answer=None, error=None):
    monkeypatch.setenv("LA_MODEL", "gemini-test")
    monkeypatch.setenv("GEMINI_API_KEY", "x")

    def fake(prompt, **_):
        if error:
            raise error
        return answer, 10, 5

    monkeypatch.setattr(model, "_gemini", fake)


def test_a_price_the_note_does_not_contain_falls_back(monkeypatch):
    _real(monkeypatch, '{"unit_price": 1.24}')
    ans, usage = model.read_ack("Confirmed at USD 12.40 per piece")
    assert usage["fallback"] is True and ans == {"unit_price": 12.4}


def test_a_price_from_the_note_is_kept(monkeypatch):
    _real(monkeypatch, '{"unit_price": 12.4}')
    ans, usage = model.read_ack("Confirmed at USD 12.40 per piece")
    assert usage["fallback"] is False and ans == {"unit_price": 12.4}


@pytest.mark.parametrize("answer", ["not json", "[1, 2]", '{"unit_price": "12.40"}', '{"unit_price": true}'])
def test_odd_answers_fall_back(monkeypatch, answer):
    _real(monkeypatch, answer)
    ans, usage = model.read_ack("Confirmed at USD 12.40")
    assert usage["fallback"] is True and ans == {"unit_price": 12.4}


def test_a_failed_model_call_falls_back_and_says_why(monkeypatch):
    monkeypatch.setattr(model, "WAITS", (0.0,))
    import httpx

    _real(monkeypatch, error=httpx.ReadTimeout("slow"))
    ans, usage = model.read_ack("Confirmed at USD 12.40")
    assert ans == {"unit_price": 12.4} and usage["fallback"] is True and usage["error"] == "ReadTimeout"
    assert usage["input_tokens"] is None


def test_card_options_always_come_from_code(monkeypatch):
    _real(monkeypatch, '{"title": "Line 131", "options": [{"id": "split", "text": "buy 999 for free"}], "note": ""}')
    card, usage = model.ask_card(
        {"line": 131, "mpn": "m", "qty": 500},
        {"unit_price": 178, "ppv": 0},
        {"stock": 120, "unit_price": 178, "lead_weeks": 52},
        [{"id": "split", "text": "a"}],
    )
    assert (
        usage["fallback"] is False and card["title"] == "Line 131" and card["options"] == [{"id": "split", "text": "a"}]
    )


def test_stand_in_and_real_model_count_prompt_characters_the_same_way(monkeypatch):
    monkeypatch.delenv("LA_MODEL", raising=False)
    _, u1 = model.read_ack("USD 1")
    _real(monkeypatch, '{"unit_price": 1}')
    _, u2 = model.read_ack("USD 1")
    assert u1["prompt_chars"] == u2["prompt_chars"]


def test_relate_credentials_come_from_one_place(monkeypatch, tmp_path):
    import importlib

    from lookagain import config

    f = tmp_path / "relate.auth"
    f.write_text("fileuser:pa:ss\n")
    monkeypatch.setenv("LA_RELATE_AUTH_FILE", str(f))
    monkeypatch.delenv("NEO4J_USERNAME", raising=False)
    monkeypatch.delenv("NEO4J_PASSWORD", raising=False)
    importlib.reload(config)
    assert (config.NEO4J_USER, config.NEO4J_PASSWORD) == ("fileuser", "pa:ss")
    monkeypatch.setenv("NEO4J_USERNAME", "envuser")
    importlib.reload(config)
    assert (config.NEO4J_USER, config.NEO4J_PASSWORD) == ("envuser", "")  # never env user + file password
    monkeypatch.undo()
    importlib.reload(config)


def test_stand_in_reports_no_tokens(monkeypatch):
    monkeypatch.delenv("LA_MODEL", raising=False)
    ans, usage = model.read_ack("Confirmed at USD 12.40")
    assert ans == {"unit_price": 12.4} and usage["input_tokens"] is None and usage["model"] == "stand-in"


def test_a_badly_shaped_answer_falls_back(monkeypatch):
    monkeypatch.setenv("LA_MODEL", "gemini-test")
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setattr(model, "_gemini", lambda prompt, **_: ('{"lines": [{"line": 999}]}', 10, 5))
    ans, usage = model.match_lines([{"line": 1, "qty": 500}])
    assert usage["fallback"] is True and [a["line"] for a in ans["lines"]] == [1]
    assert usage["input_tokens"] == 20 and usage["attempts"] == 2  # asked twice; the tokens spent are still counted


def test_a_bad_answer_is_asked_once_more_and_a_good_second_answer_is_kept(monkeypatch):
    monkeypatch.setenv("LA_MODEL", "gemini-test")
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    answers = iter(['{"lines": [{"line": 999}]}', '{"lines": [{"line": 1, "dist": "dk", "why": "in stock"}]}'])
    monkeypatch.setattr(model, "_gemini", lambda prompt, **_: (next(answers), 10, 5))
    ans, usage = model.match_lines([{"line": 1, "qty": 500}])
    assert usage["fallback"] is False and usage["attempts"] == 2 and ans["lines"][0]["why"] == "in stock"
    assert (usage["input_tokens"], usage["output_tokens"]) == (20, 10)


def test_a_card_with_changed_option_ids_falls_back(monkeypatch):
    monkeypatch.setenv("LA_MODEL", "gemini-test")
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setattr(model, "_gemini", lambda prompt, **_: ('{"title": "t", "options": [{"id": "buy_all"}]}', 1, 1))
    card, usage = model.ask_card(
        {"line": 131, "mpn": "m", "qty": 500},
        {"unit_price": 178, "ppv": 0},
        {"stock": 120, "unit_price": 178, "lead_weeks": 52},
        [{"id": "split", "text": "a"}, {"id": "skip", "text": "b"}],
    )
    assert usage["fallback"] is True and [o["id"] for o in card["options"]] == ["split", "skip"]


# --- Diagrid: an instance left open by an earlier attempt cannot act on this one -------------


def test_only_instances_of_the_current_attempt_may_act():
    from lookagain import activities_base, config

    rdir = config.RUNS / "t-attempt"
    rdir.mkdir(parents=True, exist_ok=True)
    (rdir / "live-t-attempt-120000").write_text("x")
    assert activities_base.ctxinfo({"run": "t-attempt", "instance": "t-attempt-120000"})[1] == "t-attempt-120000"
    assert activities_base.ctxinfo({"run": "t-attempt", "instance": "t-attempt-120000-L131"})  # its child workflow
    with pytest.raises(RuntimeError, match="not part of the current attempt"):
        activities_base.ctxinfo({"run": "t-attempt", "instance": "t-attempt-110000-again"})  # left over
    (rdir / "abandoned-t-attempt-120000").write_text("x")
    with pytest.raises(RuntimeError, match="abandoned"):
        activities_base.ctxinfo({"run": "t-attempt", "instance": "t-attempt-120000"})


def test_a_child_workflow_is_part_of_its_parent_run_trace():
    child = trace.otlp_span(_span(instance="r-1-L131", kind="model", name="ask_card", input_tokens=5, output_tokens=6))
    attrs = {a["key"]: a["value"] for a in child["attributes"]}
    assert child["traceId"] == trace.trace_id("r-1")
    assert child["parentSpanId"] == trace._sid("r-1", "boot", "b1")
    assert attrs["session.id"] == {"stringValue": "r-1"}
    assert attrs["dapr.workflow.instance_id"] == {"stringValue": "r-1-L131"}


def test_each_model_task_is_answered_by_its_own_crew_agent_with_only_a_read_only_tool(monkeypatch):
    from lookagain import crew

    monkeypatch.setenv("LA_MODEL", "gemini-test")
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    prompts = []
    monkeypatch.setattr(model, "_gemini", lambda p, **_: (prompts.append(p), ('{"unit_price": 12.4}', 30, 4))[1])
    ans, usage = model.read_ack("Confirmed at USD 12.40")
    assert ans == {"unit_price": 12.4} and usage["agent"] == "Acknowledgement reader" and usage["agent_calls"] == 1
    assert (
        usage["input_tokens"] == 30 and "Acknowledgement reader" in prompts[0]
    )  # CrewAI's agent prompt reached the model
    assert set(crew.AGENTS) == {"match", "read_ack", "read_status", "read_open", "ask_card"}
    assert [t.name for t in crew.tools()] == ["search_memory"]  # no tool that writes, orders or approves
    span = trace.otlp_span(
        {
            "ts": 1.0,
            "ms": 5,
            "instance": "i",
            "run": "r",
            "boot": "b",
            "kind": "model",
            "name": "read_ack",
            "line": 131,
            **usage,
        }
    )
    assert span["name"] == "agent Acknowledgement reader line 131"
    assert {"key": "gen_ai.agent.name", "value": {"stringValue": "Acknowledgement reader"}} in span["attributes"]


def test_crew_telemetry_is_off_before_crewai_loads():
    import os

    from lookagain import crew  # noqa: F401

    assert os.environ["CREWAI_DISABLE_TELEMETRY"] == "true" and os.environ["CREWAI_TRACING_ENABLED"] == "false"


def test_a_suppliers_note_is_searched_as_plain_words():
    from lookagain import graph

    p = graph.search_params('Re your PO: Carton label (barcode, model, serial), 500 pcs. "Ref" 19876.', 3)
    assert p["words"] == "Re your PO Carton label barcode model serial 500 pcs Ref 19876"


def test_an_empty_reply_asks_the_same_agent_again_without_its_tool(monkeypatch):
    from lookagain import crew

    monkeypatch.setenv("LA_MODEL", "gemini-test")
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    asked = []

    def ask(task, prompt, send, with_tools=True):
        asked.append(with_tools)
        if with_tools:
            raise type("EmptyLLMResponseError", (Exception,), {})("no content")
        return (
            '{"unit_price": 3.9, "work": "7.80 / 2"}',
            5,
            2,
            {"agent": "Acknowledgement reader", "agent_calls": 1, "without_tool": True},
        )

    monkeypatch.setattr(crew, "ON", True)
    monkeypatch.setattr(crew, "ask", ask)
    ans, usage = model.read_ack("Pedals 400 pcs at USD 7.80 per pair confirmed.", 400, 7)
    assert ans == {"unit_price": 3.9} and asked == [True, False] and usage["without_tool"] and not usage["fallback"]


def test_token_use_counts_each_model_action_per_line_and_against_the_budget(tmp_path, monkeypatch):
    from lookagain import safety, trace

    recs = [
        {"kind": "model", "name": "match_lines", "input_tokens": 900, "output_tokens": 1100, "lines": list(range(20))},
        {
            "kind": "model",
            "name": "match_lines",
            "input_tokens": 100,
            "output_tokens": 100,
            "lines": [21],
            "fallback": True,
        },
        {"kind": "model", "name": "ask_card", "input_tokens": 1500, "output_tokens": 500, "line": 7},
        {"kind": "step", "name": "submit_order"},
    ]
    monkeypatch.setattr(trace, "read", lambda run: recs)
    u = trace.token_use("x")
    m = u["by_action"]["match_lines"]
    assert (m["calls"], m["input"], m["output"], m["lines"], m["per_line"], m["stand_in"]) == (
        2,
        1000,
        1200,
        21,
        105,
        1,
    )
    assert u["by_action"]["ask_card"]["per_line"] == 2000
    assert u["total"] == 4200 and u["budget"] == safety.MAX_TOKENS_PER_RUN


def test_every_child_workflow_shares_its_runs_trace():
    from lookagain import trace

    root = trace.trace_id("s0-x-120000")
    assert {trace.trace_id(i) for i in ("s0-x-120000-L131", "s0-x-120000-ctb", "s0-x-120000-ctb-R002")} == {root}


def test_spans_wait_while_the_trace_store_is_down(monkeypatch):
    """A record sent while Nasiko's trace store restarted was lost; now it waits and goes later."""
    from lookagain import trace

    calls = []

    class R:
        def __init__(self, ok):
            self.ok, self.status_code = ok, 200 if ok else 503

        def raise_for_status(self):
            if not self.ok:
                raise RuntimeError("down")

    import httpx

    monkeypatch.setattr(trace, "_ENDPOINT", "http://127.0.0.1:9/v1/traces")
    monkeypatch.setattr(trace, "_body", lambda s: s)
    up = {"v": False}
    monkeypatch.setattr(httpx, "post", lambda *a, json=None, **k: (calls.append(list(json)), R(up["v"]))[1])
    spans = [{"spanId": str(i)} for i in range(450)]
    assert trace._post(spans) == 0
    up["v"] = True
    assert trace._post(spans) == 450 and sum(len(c) for c in calls if c) >= 450


def test_spans_the_store_refuses_for_good_are_not_retried_forever(monkeypatch):
    import httpx

    from lookagain import trace

    monkeypatch.setattr(trace, "_ENDPOINT", "http://127.0.0.1:9/v1/traces")
    monkeypatch.setattr(trace, "_body", lambda s: s)
    monkeypatch.setattr(
        httpx, "post", lambda *a, **k: type("R", (), {"status_code": 400, "raise_for_status": lambda self: None})()
    )
    assert trace._post([{"spanId": str(i)} for i in range(250)]) == 250  # counted as done, not put back


def test_crewai_keeps_its_own_record_of_each_task_with_its_usage(monkeypatch, tmp_path):
    """CrewAI's CrewOutput for each task goes to runs/<run>/crewai.jsonl, and CrewAI's own usage
    counts the tokens our model slot reported to it."""
    import json

    from lookagain import config, crew, trace

    monkeypatch.setattr(config, "RUNS", tmp_path)
    monkeypatch.setenv("LA_MODEL", "stand-in")
    (tmp_path / "zz-crew").mkdir()  # the run's folder, made by the harness
    with trace.for_instance("zz-crew-101010-L131", "po"):
        crew.ask("ask_card", 'Return {"ok": 1}', lambda p: ('{"ok": 1}', 5, 3), with_tools=False)
    row = json.loads((tmp_path / "zz-crew" / "crewai.jsonl").read_text())
    assert row["agent"] == "Card writer" and row["task"] == "ask_card"
    assert row["token_usage"]["total_tokens"] == 8 and row["token_usage"]["successful_requests"] == 1


def test_the_packed_records_carry_the_suppliers_own_rows():
    import sqlite3
    import sys

    sys.path.insert(0, "scripts")
    import pack_records

    db = sqlite3.connect(":memory:")
    orders = pack_records.ORDER.split(", ")
    delivery = [c.removeprefix("d.") for c in pack_records.DELIVERY.split(", ")]
    db.execute(f"CREATE TABLE orders ({', '.join(orders)}, scratch)")
    db.execute(f"CREATE TABLE delivery ({', '.join(delivery)})")
    db.executemany("INSERT INTO orders (id, world, qty) VALUES (?,?,?)", [(1, "w1", 5), (2, "w2", 7)])
    db.executemany("INSERT INTO delivery (order_id, expedites) VALUES (?,?)", [(1, 1), (2, 0)])
    out = pack_records.supplier(db, "w1")
    assert [(o["id"], o["world"], o["qty"]) for o in out["orders"]] == [(1, "w1", 5)]
    assert [(d["order_id"], d["expedites"]) for d in out["delivery"]] == [(1, 1)]
