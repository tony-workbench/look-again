"""Checks for the three service integrations (Diagrid, Relate, Nasiko) and the model switch.
The first group needs no running services. The Relate group writes to the running graph (under its own test PO), so it
runs only with LA_TEST_RELATE=1 and scripts/stack.sh up."""
import json
import os
import socket
import tempfile
import time

os.environ.setdefault("LA_RUNS_DIR", tempfile.mkdtemp(prefix="la-test-"))

import pytest  # noqa: E402

from lookagain import model, target, trace  # noqa: E402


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
    assert d["target"] == "catalyst" and "prj1" not in json.dumps(d)   # the project host stays out of public files
    assert "run-1" in d["status_command"]
    assert "not-a-real-token" not in json.dumps(d)   # the token never reaches a result file


def test_target_does_not_trust_a_lookalike_host(monkeypatch):
    monkeypatch.setenv("DAPR_GRPC_ENDPOINT", "https://diagrid.io.example.com:443")
    assert target.name() == "remote"


def test_catalyst_record_keeps_only_summary_fields():
    raw = {"execution": {"workflowId": "w1", "status": "completed", "input": "{...}", "secretThing": "x"},
           "history": [{"date": "d", "eventType": "TaskScheduled", "metadata": {"name": "place_order"}}],
           "verification": {"eventCount": 3}}
    kept = target._keep(raw)
    assert kept["execution"]["workflowId"] == "w1" and "secretThing" not in json.dumps(kept)
    assert kept["history"] == [{"date": "d", "type": "TaskScheduled", "name": "place_order"}]
    assert kept["event_count"] == 3


# --- Nasiko: OTLP spans that tie back to the Diagrid run ----------------------------------

def _span(**kw):
    base = {"ts": 1000.0, "run": "r", "instance": "r-1", "boot": "b1", "kind": "tool", "name": "place_order",
            "line": 123, "reason": None, "ms": 50.0, "status": "ok"}
    return {**base, **kw}


def test_trace_id_comes_from_the_instance_id():
    assert trace.trace_id("r-1") == trace.trace_id("r-1") != trace.trace_id("r-2")
    assert len(trace.trace_id("r-1")) == 32


def test_a_span_id_is_the_start_of_the_record_hash_so_a_replayed_span_counts_once():
    """Sent live and again from trace.jsonl after the run, a record is the same span in Nasiko;
    and since the id is its hash, Nasiko's copy witnesses the record's content (nasiko.witness)."""
    a = trace.emit("t-ids", "r-1", "relate", "receipts")
    b = trace.emit("t-ids", "r-1", "relate", "receipts")   # same name, same line, same boot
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
        t = {"ts": float(i), "span_id": f"s{i}", "run": run, "instance": "t-witness-000000", "boot": "b",
             "kind": "step", "name": "submit_order", "line": i + 1, "prev_hash": prev}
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
    edited[2]["line"] = 99   # edited, and the chain written again
    prev = trace.GENESIS
    for t in edited:
        t["prev_hash"] = prev
        t["hash"] = trace.digest(t)
        prev = t["hash"]
    write(edited)
    w = nasiko.witness(run, tok="x", wait_s=0)
    assert w["ok"] is False and w["n_not_in_nasiko"] >= 1 and w["n_gone_here"] >= 1
    write(recs[:2] + recs[3:])   # one removed
    assert nasiko.witness(run, tok="x", wait_s=0)["gone_here"] == ["step submit_order line 3"]


def test_retries_and_failures_are_marked_as_errors():
    assert trace.otlp_span(_span())["status"]["code"] == 1
    assert trace.otlp_span(_span(reason="RATE_LIMIT"))["status"]["code"] == 2
    assert trace.otlp_span(_span(reason="TIMEOUT"))["status"]["code"] == 2
    assert trace.otlp_span(_span(status="error:ConnectError"))["status"]["code"] == 2


def test_model_spans_carry_token_counts_but_no_text():
    sp = trace.otlp_span(_span(kind="model", name="ask_card", model="gemini-4-hydrogen", provider="gemini",
                               input_tokens=991, output_tokens=658, prompt_chars=3000, answer_chars=900))
    attrs = {a["key"]: a["value"] for a in sp["attributes"]}
    assert attrs["gen_ai.usage.input_tokens"] == {"intValue": "991"}
    assert attrs["gen_ai.request.model"] == {"stringValue": "gemini-4-hydrogen"}
    assert attrs["session.id"] == {"stringValue": "r-1"}
    assert not any("prompt" in k and "chars" not in k for k in attrs)


def test_prompt_and_answer_text_are_never_exported():
    sp = trace.otlp_span(_span(kind="model", name="ask_card", prompt="SECRET-PROMPT", answer="SECRET-ANSWER",
                               detail="SECRET-DETAIL", input_tokens=1, output_tokens=1))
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
    assert b1["endTimeUnixNano"] == str(int(15.0 * 1e9))    # the kill, not its last span
    assert b2["status"]["code"] == 1 and len(out) == 3 + 3   # i-2's span stays in i-2's trace
    other = trace.frame_spans(run, "i-2", ["b1", "b2"], events, "TERMINATED")
    assert [s["name"] for s in other[:2]] == ["purchase_run i-2", "worker boot 2 (b2)"]
    assert other[0]["status"]["code"] == 2


def test_post_sends_in_batches_and_reports_failure(monkeypatch):
    import httpx
    sent = []

    class R:
        def __init__(self, ok): self.ok, self.status_code = ok, 200 if ok else 503
        def raise_for_status(self):
            if not self.ok:
                raise httpx.HTTPError("down")
    monkeypatch.setattr(trace, "_ENDPOINT", "http://otlp.test/v1/traces")
    monkeypatch.setattr(httpx, "post", lambda url, json, headers, timeout: (sent.append(len(json["resourceSpans"][0]["scopeSpans"][0]["spans"])), R(len(sent) < 2))[1])
    assert trace.post([trace.otlp_span(_span())] * 450) is False
    assert sent == [200, 200]                                  # stopped at the failed batch


# --- Nasiko read-back -----------------------------------------------------------------------

def test_nasiko_summary_counts_every_span_once_and_reads_errors_and_tokens():
    from lookagain import nasiko
    spans = {"a": {"span_id": "a", "name": "tool place_order line 150", "status_code": "ERROR", "status_message": "TIMEOUT"},
             "b": {"span_id": "b", "name": "model ask_card line 131", "status_code": "OK", "input_tokens": 991,
                   "output_tokens": 658, "model": "gemini-4-hydrogen"},
             "c": {"span_id": "c", "name": "worker boot 1 (x) killed", "status_code": "ERROR"},
             "d": {"span_id": "d", "name": "purchase_run r-1", "status_code": "OK"}}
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

    def fake(prompt):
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


@pytest.mark.parametrize("answer", ['not json', '[1, 2]', '{"unit_price": "12.40"}', '{"unit_price": true}'])
def test_odd_answers_fall_back(monkeypatch, answer):
    _real(monkeypatch, answer)
    ans, usage = model.read_ack("Confirmed at USD 12.40")
    assert usage["fallback"] is True and ans == {"unit_price": 12.4}


def test_a_failed_model_call_falls_back_and_says_why(monkeypatch):
    import httpx
    _real(monkeypatch, error=httpx.ReadTimeout("slow"))
    ans, usage = model.read_ack("Confirmed at USD 12.40")
    assert ans == {"unit_price": 12.4} and usage["fallback"] is True and usage["error"] == "ReadTimeout"
    assert usage["input_tokens"] is None


def test_card_options_always_come_from_code(monkeypatch):
    _real(monkeypatch, '{"title": "Line 131", "options": [{"id": "split", "text": "buy 999 for free"}], "note": ""}')
    card, usage = model.ask_card({"line": 131, "mpn": "m", "qty": 500}, {"unit_price": 178, "ppv": 0},
                                 {"stock": 120, "unit_price": 178, "lead_weeks": 52}, [{"id": "split", "text": "a"}])
    assert usage["fallback"] is False and card["title"] == "Line 131" and card["options"] == [{"id": "split", "text": "a"}]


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
    assert (config.NEO4J_USER, config.NEO4J_PASSWORD) == ("envuser", "")   # never env user + file password
    monkeypatch.undo()
    importlib.reload(config)

def test_stand_in_reports_no_tokens(monkeypatch):
    monkeypatch.delenv("LA_MODEL", raising=False)
    ans, usage = model.read_ack("Confirmed at USD 12.40")
    assert ans == {"unit_price": 12.4} and usage["input_tokens"] is None and usage["model"] == "stand-in"


def test_a_badly_shaped_answer_falls_back(monkeypatch):
    monkeypatch.setenv("LA_MODEL", "gemini-test")
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setattr(model, "_gemini", lambda prompt: ('{"lines": [{"line": 999}]}', 10, 5))
    ans, usage = model.match_lines([{"line": 1, "qty": 500}])
    assert usage["fallback"] is True and [a["line"] for a in ans["lines"]] == [1]
    assert usage["input_tokens"] == 20 and usage["attempts"] == 2   # asked twice; the tokens spent are still counted


def test_a_bad_answer_is_asked_once_more_and_a_good_second_answer_is_kept(monkeypatch):
    monkeypatch.setenv("LA_MODEL", "gemini-test")
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    answers = iter(['{"lines": [{"line": 999}]}', '{"lines": [{"line": 1, "dist": "dk", "why": "in stock"}]}'])
    monkeypatch.setattr(model, "_gemini", lambda prompt: (next(answers), 10, 5))
    ans, usage = model.match_lines([{"line": 1, "qty": 500}])
    assert usage["fallback"] is False and usage["attempts"] == 2 and ans["lines"][0]["why"] == "in stock"
    assert (usage["input_tokens"], usage["output_tokens"]) == (20, 10)


def test_a_card_with_changed_option_ids_falls_back(monkeypatch):
    monkeypatch.setenv("LA_MODEL", "gemini-test")
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setattr(model, "_gemini", lambda prompt: ('{"title": "t", "options": [{"id": "buy_all"}]}', 1, 1))
    card, usage = model.ask_card({"line": 131, "mpn": "m", "qty": 500}, {"unit_price": 178, "ppv": 0},
                                 {"stock": 120, "unit_price": 178, "lead_weeks": 52},
                                 [{"id": "split", "text": "a"}, {"id": "skip", "text": "b"}])
    assert usage["fallback"] is True and [o["id"] for o in card["options"]] == ["split", "skip"]


# --- Relate (needs scripts/stack.sh) ---------------------------------------------------------

def _up(variable, default):
    from urllib.parse import urlsplit
    endpoint = urlsplit(os.environ.get(variable) or default)
    if endpoint.hostname not in {"127.0.0.1", "localhost"} or not endpoint.port:
        return False
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", endpoint.port)) == 0


relate = pytest.mark.skipif(os.environ.get("LA_TEST_RELATE") != "1" or not (
    _up("NEO4J_URI", "bolt://127.0.0.1:7687") and _up("LA_RELATE_MCP", "http://127.0.0.1:7688/mcp")
),
                            reason="set LA_TEST_RELATE=1 with scripts/stack.sh up")


@relate
def test_relate_mcp_is_read_only():
    from lookagain.memory import Memory
    m = Memory()
    assert set(m.tools()) == {"read_cypher", "get_schema"}
    with pytest.raises(PermissionError):
        m.call("write_cypher", {"statement": "CREATE (:ShouldNotExist)"})
    with pytest.raises((PermissionError, RuntimeError)):            # a write through the read tool
        m.read("CREATE (:ShouldNotExist {t: 1})")
    from lookagain import graph
    assert graph.run("MATCH (n:ShouldNotExist) RETURN count(n) AS n")[0]["n"] == 0


@relate
def test_memory_refuses_a_server_that_can_write(monkeypatch):
    from lookagain import memory
    monkeypatch.setattr(memory.Memory, "_offered", lambda self: ["read_cypher", "write_cypher", "get_schema"])
    with pytest.raises(PermissionError):
        memory.Memory()


@relate
def test_offer_reads_form_a_supersedes_chain_and_changes_are_found():
    from lookagain import graph
    graph.setup()
    po = "PO-TEST-CHAIN"
    graph.wipe_po(po)
    graph.save_bom(po, "t", "look_again", [{"line": 1, "mpn": "T-1", "manufacturer": "m", "kind": "k", "package": "p",
                                            "description": "test battery", "qty_per_bike": 1, "approved_price": 10.0,
                                            "ppv": 0.05, "alt": False, "designators": ["A"], "xy": [[0, 0, 0]]}])
    o = {"unit_price": 10.0, "stock": 100, "lead_weeks": 0, "packaging": "c", "moq": 1, "fingerprint": "f1"}
    graph.save_offer(po, 1, "dk", o, "approval", 1)
    graph.save_offer(po, 1, "dk", {**o, "stock": 5, "fingerprint": "f2"}, "pre_order", 2)
    ch = graph.changes_since(po, 0)
    assert [(c["line"], c["stock_from"], c["stock_to"]) for c in ch] == [(1, 100, 5)]
    w = graph.why(po, 1)
    assert [r["changed"] for r in w["reads"]] == [False, True]
    assert graph.search_parts(po, "battery")[0]["line"] == 1
    # a read written just now is what the read-only MCP server returns next
    from lookagain.memory import Memory
    graph.save_offer(po, 1, "dk", {**o, "stock": 4, "fingerprint": "f3"}, "pre_order", 3)
    seen = Memory().why(po, 1, min_seq=3)
    assert max(r["seq"] for r in seen["reads"]) == 3
    graph.wipe_po(po)


@relate
def test_overlapping_reads_supersede_only_the_newest():
    from lookagain import graph
    graph.setup()
    po = "PO-TEST-OVERLAP"
    graph.wipe_po(po)
    graph.save_bom(po, "t", "look_again", [{"line": 1, "mpn": "T-1", "manufacturer": "m", "kind": "k", "package": "p",
                                            "description": "x", "qty_per_bike": 1, "approved_price": 10.0,
                                            "ppv": 0.05, "alt": False, "designators": ["A"], "xy": [[0, 0, 0]]}])
    o = {"unit_price": 10.0, "stock": 100, "lead_weeks": 0, "packaging": "c", "moq": 1, "fingerprint": "f1"}
    graph.save_offer(po, 1, "dk", o, "approval", 2)
    graph.save_offer(po, 1, "dk", o, "approval", 1)          # arrives late: older seq, nothing newer to close
    graph.save_offer(po, 1, "dk", {**o, "fingerprint": "f9"}, "pre_order", 3)
    rows = graph.run("MATCH (n:Offer {po: $po})-[:SUPERSEDES]->(o:Offer) RETURN n.seq AS n, o.seq AS o ORDER BY n, o", po=po)
    assert [(r["n"], r["o"]) for r in rows] == [(3, 2)]
    open_ = graph.run("MATCH (o:Offer {po: $po}) WHERE o.closedAt IS NULL RETURN o.seq AS s", po=po)
    assert [r["s"] for r in open_] == [3]
    graph.wipe_po(po)


# --- Diagrid: an instance left open by an earlier attempt cannot act on this one -------------

def test_only_instances_of_the_current_attempt_may_act():
    from lookagain import activities, config
    rdir = config.RUNS / "t-attempt"
    rdir.mkdir(parents=True, exist_ok=True)
    (rdir / "live-t-attempt-120000").write_text("x")
    assert activities._ctxinfo({"run": "t-attempt", "instance": "t-attempt-120000"})[1] == "t-attempt-120000"
    assert activities._ctxinfo({"run": "t-attempt", "instance": "t-attempt-120000-L131"})  # its child workflow
    with pytest.raises(RuntimeError, match="not part of the current attempt"):
        activities._ctxinfo({"run": "t-attempt", "instance": "t-attempt-110000-again"})   # left over
    (rdir / "abandoned-t-attempt-120000").write_text("x")
    with pytest.raises(RuntimeError, match="abandoned"):
        activities._ctxinfo({"run": "t-attempt", "instance": "t-attempt-120000"})


def test_a_child_workflow_is_part_of_its_parent_run_trace():
    child = trace.otlp_span(_span(instance="r-1-L131", kind="model", name="ask_card", input_tokens=5, output_tokens=6))
    attrs = {a["key"]: a["value"] for a in child["attributes"]}
    assert child["traceId"] == trace.trace_id("r-1")
    assert child["parentSpanId"] == trace._sid("r-1", "boot", "b1")
    assert attrs["session.id"] == {"stringValue": "r-1"}
    assert attrs["dapr.workflow.instance_id"] == {"stringValue": "r-1-L131"}


@relate
def test_a_rulegate_decision_is_linked_to_its_rule_line_the_offer_and_the_order():
    from lookagain import graph
    graph.setup()
    po = "PO-TEST-DECIDE"
    graph.wipe_po(po)
    graph.save_bom(po, "t", "look_again", [{"line": 1, "mpn": "T-1", "manufacturer": "m", "kind": "k", "package": "p",
                                            "description": "x", "qty_per_bike": 1, "approved_price": 10.0,
                                            "ppv": 0.05, "alt": False, "designators": ["A"], "xy": [[0, 0, 0]]}])
    o = {"unit_price": 10.0, "stock": 100, "lead_weeks": 0, "packaging": "c", "moq": 1, "fingerprint": "f1"}
    graph.save_offer(po, 1, "dk", o, "pre_order", 1)
    graph.save_decision(po, 1, "dk", {"kind": "order.resend", "decision": "do_first", "first": ["order.lookup"],
                                      "why": ["sent before"], "rules": ["lookup-before-resend"]})
    graph.save_decision(po, 1, "dk", {"kind": "order.place", "decision": "allow", "first": [], "why": [],
                                      "rules": ["approval-before-order"]})
    graph.order_begin(po, 1, "dk", "r", 100, 10.0)
    graph.order_complete(po, 1, "dk", "r", {"order_id": 9}, 100, 10.0, "sent")
    graph.link_order_decision(po, 1, "dk")
    w = graph.why(po, 1)
    assert [(d["decision"], d["rules"]) for d in w["decisions"]] == [
        ("do_first", ["policy/purchasing.md:7"]), ("allow", ["policy/purchasing.md:5"])]
    assert w["orders"][0]["allowed_by"] == "order.place"
    # one query lists, for the line: each decision with its rule line, the PO and the offer it read, and the order it allowed
    assert w["po"] == po and all(len(d["read"]) == 1 and d["read"][0]["dist"] == "dk" for d in w["decisions"])
    on = graph.run("MATCH (d:Decision {po: $po})-[:ON_READ]->(o:Offer) RETURN count(d) AS n", po=po)[0]["n"]
    assert on == 2
    doc = graph.run("MATCH (:Decision {po: $po})-[:BY_RULE]->(:RuleLine)-[:IN]->(d:Document) RETURN DISTINCT d.path AS p", po=po)
    assert [r["p"] for r in doc] == ["policy/purchasing.md"]
    graph.wipe_po(po)


@relate
def test_parts_search_mixes_words_and_vectors_and_runs_through_the_read_only_mcp_server():
    from lookagain import graph
    from lookagain.bom import BOM
    from lookagain.memory import Memory
    po = f"PO-T-SEARCH-{time.time_ns()}"
    graph.save_bom(po, "t", "look_again", [b.to_dict() for b in BOM])
    try:
        hit = Memory().search(po, "battery pack", 3)
        assert hit[0]["line"] == 131 and set(hit[0]["found_by"]) == {"vector", "words"}
        assert 131 in [h["line"] for h in Memory().search(po, "batteries", 3)]   # no word matches; the vector finds it
        assert Memory().search(po, "zzqx", 3) == []                                # nonsense finds nothing
        assert graph.search_parts(po, "battery pack", 3) == hit                   # same answer over Bolt
    finally:
        graph.wipe_po(po)


def test_each_model_task_is_answered_by_its_own_crew_agent_with_only_a_read_only_tool(monkeypatch):
    from lookagain import crew
    monkeypatch.setenv("LA_MODEL", "gemini-test")
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    prompts = []
    monkeypatch.setattr(model, "_gemini", lambda p: (prompts.append(p), ('{"unit_price": 12.4}', 30, 4))[1])
    ans, usage = model.read_ack("Confirmed at USD 12.40")
    assert ans == {"unit_price": 12.4} and usage["agent"] == "Acknowledgement reader" and usage["agent_calls"] == 1
    assert usage["input_tokens"] == 30 and "Acknowledgement reader" in prompts[0]   # CrewAI's agent prompt reached the model
    assert set(crew.AGENTS) == {"match", "read_ack", "ask_card"}
    assert [t.name for t in crew.tools()] == ["search_memory"]   # no tool that writes, orders or approves
    span = trace.otlp_span({"ts": 1.0, "ms": 5, "instance": "i", "run": "r", "boot": "b", "kind": "model",
                            "name": "read_ack", "line": 131, **usage})
    assert span["name"] == "agent Acknowledgement reader line 131"
    assert {"key": "gen_ai.agent.name", "value": {"stringValue": "Acknowledgement reader"}} in span["attributes"]


def test_crew_telemetry_is_off_before_crewai_loads():
    import os
    from lookagain import crew  # noqa: F401
    assert os.environ["CREWAI_DISABLE_TELEMETRY"] == "true" and os.environ["CREWAI_TRACING_ENABLED"] == "false"


# --- Nasiko's LLM router and MCP gateway (no services: HTTP is faked) -----------------------

class _Resp:
    def __init__(self, body, status=200, headers=None):
        self._body, self.status_code, self.headers = body, status, headers or {"content-type": "application/json"}
        self.text = json.dumps(body)

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            import httpx
            raise httpx.HTTPStatusError("bad", request=None, response=self)


def _nasiko_llm_file(token="tok-llm"):
    from lookagain import config
    (config.RUNS / "nasiko-llm.json").write_text(json.dumps({"agent_id": "a1", "token": token}))


def test_the_nasiko_provider_needs_the_switch_and_a_token(monkeypatch):
    from lookagain import config
    monkeypatch.setenv("LA_MODEL", "gemini-4-hydrogen")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("NASIKO_LLM_TOKEN", raising=False)
    monkeypatch.setenv("LA_MODEL_VIA", "nasiko")
    (config.RUNS / "nasiko-llm.json").unlink(missing_ok=True)
    assert model.provider() == "stand-in"            # switched on, but no token yet
    _nasiko_llm_file()
    assert model.provider() == "nasiko"
    monkeypatch.setenv("LA_MODEL_VIA", "fal")
    monkeypatch.delenv("FAL_KEY", raising=False)
    monkeypatch.delenv("FAL_KEY_B64", raising=False)
    assert model.provider() == "stand-in"            # the file alone does not switch it on


def test_the_nasiko_provider_posts_openai_chat_with_the_token_and_reads_usage(monkeypatch):
    import httpx
    _nasiko_llm_file("tok-llm")
    monkeypatch.setenv("LA_MODEL", "gemini-4-hydrogen")
    monkeypatch.setenv("NASIKO_URL", "http://nasiko.test:8080/")
    sent = {}

    def post(url, headers, timeout, json):
        sent.update(url=url, headers=headers, json=json)
        return _Resp({"choices": [{"message": {"role": "assistant", "content": '{"unit_price": 1}'}}],
                      "usage": {"prompt_tokens": 81, "completion_tokens": 7}})
    monkeypatch.setattr(httpx, "post", post)
    text, tin, tout = model._nasiko("hello", traceparent="00-" + "a" * 32 + "-" + "b" * 16 + "-01")
    assert (text, tin, tout) == ('{"unit_price": 1}', 81, 7)
    assert sent["url"] == "http://nasiko.test:8080/v1/chat/completions"
    assert sent["headers"]["Authorization"] == "Bearer tok-llm"
    assert sent["headers"]["traceparent"].startswith("00-" + "a" * 32)
    assert [m["role"] for m in sent["json"]["messages"]] == ["system", "user"]
    assert sent["json"]["messages"][1]["content"] == "hello" and sent["json"]["model"] == "gemini-4-hydrogen"


def test_a_model_call_through_nasiko_names_the_instance_trace_even_from_another_thread(monkeypatch):
    import threading
    from lookagain import crew
    _nasiko_llm_file()
    monkeypatch.setenv("LA_MODEL", "gemini-4-hydrogen")
    monkeypatch.setenv("LA_MODEL_VIA", "nasiko")
    seen = []

    def fake(prompt, traceparent=None):
        seen.append(traceparent)
        return '{"unit_price": 0.0385, "work": "0.0385"}', 10, 3
    monkeypatch.setattr(model, "_nasiko", fake)

    def ask_in_a_thread(task, prompt, send, with_tools=True):   # the crew may run the model call in a thread of its own
        out = []
        t = threading.Thread(target=lambda: out.append(send(prompt)))
        t.start()
        t.join()
        text, tin, tout = out[0]
        return text, tin, tout, {"agent": "Acknowledgement reader", "agent_calls": 1}
    monkeypatch.setattr(crew, "ON", True)
    monkeypatch.setattr(crew, "ask", ask_in_a_thread)
    with trace.for_instance("run-7-L131"):
        ans, usage = model.read_ack("Confirmed at USD 0.0385 each.", 200, 131)
    assert ans == {"unit_price": 0.0385} and usage["provider"] == "nasiko" and usage["fallback"] is False
    assert seen == [trace.traceparent("run-7")]               # a child workflow belongs to its parent's trace
    assert seen[0].split("-")[1] == trace.trace_id("run-7")
    assert seen[0].split("-")[2] == trace._sid("run-7", "boot", trace.BOOT)   # under this worker boot's span
    assert trace.traceparent() is None                         # outside an activity: no trace named


def test_a_failed_nasiko_call_still_falls_back(monkeypatch):
    import httpx
    from lookagain import crew
    _nasiko_llm_file()
    monkeypatch.setenv("LA_MODEL", "gemini-4-hydrogen")
    monkeypatch.setenv("LA_MODEL_VIA", "nasiko")
    monkeypatch.setattr(crew, "ON", False)

    def down(prompt, traceparent=None):
        raise httpx.ConnectError("refused")
    monkeypatch.setattr(model, "_nasiko", down)
    ans, usage = model.read_ack("Confirmed at USD 12.40 each.")
    assert usage["fallback"] is True and usage["error"] == "ConnectError" and ans == {"unit_price": 12.4}


def test_a_model_span_answered_by_nasiko_is_not_priced_twice():
    sp = trace.otlp_span(_span(kind="model", name="read_ack", provider="nasiko", model="gemini-4-hydrogen",
                               input_tokens=817, output_tokens=392, agent="Acknowledgement reader"))
    attrs = {a["key"]: a["value"] for a in sp["attributes"]}
    assert not any(k.startswith("gen_ai.usage") or k == "gen_ai.operation.name" for k in attrs)
    assert attrs["look_again.input_tokens"] == {"intValue": "817"}
    other = trace.otlp_span(_span(kind="model", name="read_ack", provider="fal", input_tokens=5, output_tokens=2))
    assert any(a["key"] == "gen_ai.usage.input_tokens" for a in other["attributes"])


class _Gateway:
    """A fake MCP endpoint: Nasiko's gateway (prefixed tools) or Relate's own server."""
    def __init__(self, tools, prefix="", fail=False):
        self.tools, self.prefix, self.fail, self.calls = tools, prefix, fail, []

    def __call__(self, url, headers, json, timeout):
        import httpx
        if self.fail:
            raise httpx.ConnectError("refused")
        self.calls.append({"url": url, "headers": dict(headers), "body": json})
        m = json.get("method")
        if m == "initialize":
            return _Resp({"jsonrpc": "2.0", "id": json["id"], "result": {"serverInfo": {"name": "MCP Gateway"}}},
                         headers={"content-type": "application/json", "mcp-session-id": "s1"})
        if m == "tools/list":
            return _Resp({"jsonrpc": "2.0", "id": json["id"], "result": {"tools": [{"name": n} for n in self.tools]}})
        if m == "tools/call":
            return _Resp({"jsonrpc": "2.0", "id": json["id"],
                          "result": {"content": [{"type": "text", "text": '{"rows": [{"line": 30}]}'}]}})
        return _Resp({})


def _gateway_file(prefix="a096c18bc25442a5"):
    from lookagain import config
    (config.RUNS / "nasiko-mcp.json").write_text(json.dumps({"prefix": prefix, "token": "tok-mcp"}))


def _no_gateway_file():
    from lookagain import config
    (config.RUNS / "nasiko-mcp.json").unlink(missing_ok=True)


def test_memory_goes_through_the_gateway_when_it_is_set_up(monkeypatch):
    import httpx
    from lookagain import memory
    p = "a096c18bc25442a5"
    _gateway_file(p)
    monkeypatch.delenv("LA_MEMORY_VIA", raising=False)
    monkeypatch.delenv("NASIKO_MCP_TOKEN", raising=False)
    monkeypatch.setenv("NASIKO_URL", "http://nasiko.test:8080")
    gw = _Gateway([f"{p}__read_cypher", f"{p}__get_schema", "nasiko_connect_toolkit"])
    monkeypatch.setattr(httpx, "post", gw)
    m = memory.Memory()
    assert m.via == "nasiko" and m.tools() == ["read_cypher", "get_schema"]   # the prefix stripped
    with trace.for_instance("run-9"):
        assert m.read("MATCH (n) RETURN n.line AS line") == [{"line": 30}]
    call = gw.calls[-1]
    assert call["url"] == "http://nasiko.test:8080/api/mcp" and call["headers"]["Authorization"] == "Bearer tok-mcp"
    assert call["body"]["params"]["name"] == f"{p}__read_cypher"
    assert call["headers"]["traceparent"] == trace.traceparent("run-9")
    assert call["headers"]["Mcp-Session-Id"] == "s1"
    with pytest.raises(PermissionError):   # nothing but the two reads is ever called
        m.call("nasiko_connect_toolkit", {"toolkit": "gmail"})
    _no_gateway_file()


@pytest.mark.parametrize("extra", ["a096c18bc25442a5__write_cypher", "0123456789abcdef__send_email", "nasiko_call_tool"])
def test_memory_refuses_a_gateway_that_offers_more_than_the_two_reads(monkeypatch, extra):
    import httpx
    from lookagain import memory
    p = "a096c18bc25442a5"
    _gateway_file(p)
    monkeypatch.setenv("LA_MEMORY_VIA", "nasiko")
    monkeypatch.setattr(httpx, "post", _Gateway([f"{p}__read_cypher", f"{p}__get_schema", extra]))
    with pytest.raises(PermissionError):
        memory.Memory()
    _no_gateway_file()


def test_memory_falls_back_to_relate_directly_only_when_the_gateway_was_just_the_default(monkeypatch):
    import httpx
    from lookagain import memory
    _gateway_file()
    monkeypatch.delenv("LA_MEMORY_VIA", raising=False)
    direct = _Gateway(["read_cypher", "get_schema"])
    gateway = _Gateway([], fail=True)
    monkeypatch.setattr(httpx, "post", lambda url, **kw: (gateway if "/api/mcp" in url else direct)(url, **kw))
    m = memory.Memory()
    assert m.via == "direct" and m.prefix == ""
    assert direct.calls[0]["headers"]["Authorization"].startswith("Basic ")
    assert "traceparent" not in direct.calls[-1]["headers"]
    monkeypatch.setenv("LA_MEMORY_VIA", "nasiko")   # asked for by name: no silent fallback
    with pytest.raises(httpx.ConnectError):
        memory.Memory()
    _no_gateway_file()
    monkeypatch.delenv("LA_MEMORY_VIA")
    assert memory.default_via() == "direct"


def test_the_fal_converter_speaks_openai_and_needs_its_secret(monkeypatch):
    from fastapi.testclient import TestClient
    from lookagain import fal_openai
    monkeypatch.setattr(model, "_fal_key", lambda: "fal-test")
    got = {}

    def fal_chat(system, prompt, name, max_tokens=8000):
        got.update(system=system, prompt=prompt, name=name, max_tokens=max_tokens)
        return '{"ok": true}', 120, 30
    monkeypatch.setattr(model, "fal_chat", fal_chat)
    c = TestClient(fal_openai.app)
    secret = fal_openai.secret()
    assert oct(fal_openai.SECRET_FILE.stat().st_mode)[-3:] == "600"
    assert c.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "x"}]}).status_code == 401
    assert c.get("/v1/models", headers={"Authorization": "Bearer wrong"}).status_code == 401
    h = {"Authorization": f"Bearer {secret}"}
    assert [m["id"] for m in c.get("/v1/models", headers=h).json()["data"]] == [fal_openai.MODEL]
    r = c.post("/v1/chat/completions", headers=h, json={
        "model": fal_openai.MODEL, "max_tokens": 900,
        "messages": [{"role": "system", "content": "be exact"}, {"role": "user", "content": [{"type": "text", "text": "hi"}]}]})
    body = r.json()
    assert r.status_code == 200 and body["choices"][0]["message"]["content"] == '{"ok": true}'
    assert body["usage"] == {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150}
    assert got == {"system": "be exact", "prompt": "hi", "name": fal_openai.MODEL, "max_tokens": 900}
    other = c.post("/v1/chat/completions", headers=h, json={"model": "some-other-model", "messages": [{"role": "user", "content": "x"}]})
    assert other.status_code == 404   # the secret cannot spend on another model
    s = c.post("/v1/chat/completions", headers=h, json={"stream": True, "messages": [{"role": "user", "content": "x"}]})
    assert '"total_tokens": 150' in s.text and s.text.rstrip().endswith("data: [DONE]")
    assert "fal-test" not in c.get("/health").text


def test_nasiko_readback_splits_router_cost_and_gateway_requests_by_kill_and_boot(monkeypatch):
    import base64
    from lookagain import nasiko
    inst, boots, kill = "r-1", ["b1", "b2"], 1796734400.0
    enc = lambda raw: base64.b64encode(f"Span:{raw}".encode()).decode()   # noqa: E731
    b1, b2 = trace._sid(inst, "boot", "b1"), trace._sid(inst, "boot", "b2")
    spans = {
        "r1": {"id": enc("q1"), "span_id": "q1", "name": "request", "parent_id": enc(b1), "start_time": "2026-12-08T12:53:10Z"},
        "c1": {"id": enc("c1"), "span_id": "c1", "name": "gen_ai.chat", "parent_id": enc("q1"), "model": "gemini-4-hydrogen",
               "provider": "look-again-fal-converter", "input_tokens": 817, "output_tokens": 429,
               "start_time": "2026-12-08T12:53:10Z"},
        "r2": {"id": enc("q2"), "span_id": "q2", "name": "request", "parent_id": enc(b2), "start_time": "2026-12-08T12:53:30Z"},
        "c2": {"id": enc("c2"), "span_id": "c2", "name": "gen_ai.chat", "parent_id": enc("q2"), "model": "gemini-4-hydrogen",
               "provider": "look-again-fal-converter", "input_tokens": 817, "output_tokens": 750,
               "start_time": "2026-12-08T12:53:30Z"},
        "r3": {"id": enc("q3"), "span_id": "q3", "name": "request", "parent_id": enc(b2), "start_time": "2026-12-08T12:53:31Z"},
    }
    details = {"c1": {"cost_summary": {"total": {"cost": 0.004444}}}, "c2": {"cost_summary": {"total": {"cost": 0.006851}}},
               "q1": {"attributes": {"http": {"route": "POST /v1/chat/completions"}}},
               "q2": {"attributes": {"http": {"route": "POST /v1/chat/completions"}}},
               "q3": {"attributes": {"http": {"route": "POST /api/mcp"}}}}
    monkeypatch.setattr(nasiko, "span_detail", lambda tid, sid, tok: details.get(sid, {}))
    kill = nasiko._epoch("2026-12-08T12:53:20Z")
    out = nasiko.nasiko_side("t", {"data": {"trace": {"span_lookup": spans}}}, "tok", inst, boots, [kill])
    r = out["router"]
    assert r["all"] == {"calls": 2, "input_tokens": 1634, "output_tokens": 1179, "cost_usd": 0.011295, "unpriced_calls": 0}
    assert r["before_kill"]["cost_usd"] == 0.004444 and r["after_kill"]["output_tokens"] == 750
    assert r["by_boot"]["b1"]["calls"] == 1 and r["by_boot"]["b2"]["cost_usd"] == 0.006851
    assert r["models"] == ["look-again-fal-converter/gemini-4-hydrogen"]
    assert out["gateway_requests"] == {"all": 1, "before_kill": 0, "after_kill": 1, "by_boot": {"b2": 1}}
    assert out["server_requests"] == {"POST /v1/chat/completions": 2, "POST /api/mcp": 1}


def test_setup_keeps_the_tokens_in_private_files_and_never_returns_them(monkeypatch):
    import httpx
    from lookagain import fal_openai, nasiko
    reqs = []

    def answer(method):
        def f(url, headers=None, timeout=None, json=None, params=None):
            path = url.split("8080", 1)[-1]
            reqs.append((method, path, json))
            data = {("GET", "/api/custom-providers"): [],
                    ("POST", "/api/custom-providers"): {"id": "p1", "label": "look-again-fal-converter"},
                    ("GET", "/api/llm-configs"): [],
                    ("POST", "/api/llm-configs"): {"id": "c1"},
                    ("PATCH", "/api/agents/a1/llm-config"): {},
                    ("POST", "/api/agents/a1/llm-token"): {"token": "SECRET-LLM", "expires_at": "2027-01-01"},
                    ("GET", "/api/mcp/connectors"): {"created_by_you": []},
                    ("POST", "/api/mcp/connectors"): {"id": "a096c18b-c254-42a5-8008-d34b8d9319dd", "setup_status": "active"},
                    ("PUT", "/api/mcp/agents/a1/connectors/a096c18b-c254-42a5-8008-d34b8d9319dd"): {},
                    ("POST", "/api/agents/a1/mcp-token"): {"token": "SECRET-MCP"}}[(method, path)]
            r = _Resp({"data": data})
            r.request = type("Q", (), {"method": method, "url": type("U", (), {"path": path})()})()
            return r
        return f
    for m in ("get", "post", "patch", "put"):
        monkeypatch.setattr(httpx, m, answer(m.upper()))
    monkeypatch.setattr(nasiko, "URL", "http://nasiko.test:8080")
    out = {"llm": nasiko.setup_llm("admin", "a1", "gemini-4-hydrogen"), "mcp": nasiko.setup_mcp("admin", "a1")}
    assert "SECRET" not in json.dumps(out)
    assert out["mcp"]["prefix"] == "a096c18bc25442a5"
    for f, tok in ((nasiko.LLM_FILE, "SECRET-LLM"), (nasiko.MCP_FILE, "SECRET-MCP")):
        assert json.loads(f.read_text())["token"] == tok and oct(f.stat().st_mode)[-3:] == "600"
    prov = next(j for m, p, j in reqs if (m, p) == ("POST", "/api/custom-providers"))
    assert prov["kind"] == "openai" and prov["api_key"] == fal_openai.secret()
    cfg = next(j for m, p, j in reqs if (m, p) == ("POST", "/api/llm-configs"))
    assert cfg["provider"] == "look-again-fal-converter" and cfg["pinned_model"] == "gemini-4-hydrogen"
    con = next(j for m, p, j in reqs if (m, p) == ("POST", "/api/mcp/connectors"))
    assert con["transport"] == "streamable_http" and con["auth_type"] == "basic"
    nasiko.LLM_FILE.unlink()
    nasiko.MCP_FILE.unlink()


def test_the_crews_search_reads_only_the_po_of_the_task(monkeypatch):
    from lookagain import crew, memory
    seen = []
    monkeypatch.setattr(memory, "Memory", lambda: type("M", (), {"search": lambda self, po, w, k: seen.append(po) or []})())
    with trace.for_instance("i", "PO-OURS"):
        tool = crew.tools()[0]
    tool._run(words="battery", po="PO-SOMEONE-ELSE")   # a PO the model names is ignored
    assert seen == ["PO-OURS"]


def test_the_fal_converter_refuses_everyone_when_its_secret_is_too_short(monkeypatch):
    from fastapi.testclient import TestClient
    from lookagain import fal_openai
    monkeypatch.setattr(fal_openai, "_SECRET", [""])
    c = TestClient(fal_openai.app)
    assert c.get("/v1/models", headers={"Authorization": "Bearer "}).status_code == 401


def test_a_suppliers_note_is_searched_as_plain_words():
    from lookagain import graph
    p = graph.search_params('Re your PO: Carton label (barcode, model, serial), 500 pcs. "Ref" 19876.', 3)
    assert p["words"] == "Re your PO Carton label barcode model serial 500 pcs Ref 19876"


@relate
def test_an_ack_that_names_only_the_part_finds_its_line(monkeypatch):
    from lookagain import activities, graph
    from lookagain.bom import BOM, BY_LINE
    monkeypatch.setattr(activities, "_ctxinfo", lambda inp: (inp["run"], "t-unlined-000000"))
    # This test also runs against a fresh graph without any existing purchase orders.
    graph.setup()
    po = f"PO-T-ACK-{time.time_ns()}"
    try:
        graph.save_bom(po, "t", "look_again", [part.to_dict() for part in BOM])
        b = BY_LINE[117]
        line, how = activities._line_for({"run": "t-unlined", "po": po},
                                         {"order_id": 1, "note": f"Re your PO: {b.description}, {b.qty} pcs confirmed."})
        assert (line, sorted(how)) == (117, ["vector", "words"])
    finally:
        graph.wipe_po(po)


def test_an_empty_reply_asks_the_same_agent_again_without_its_tool(monkeypatch):
    from lookagain import crew
    monkeypatch.setenv("LA_MODEL", "gemini-test")
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    asked = []

    def ask(task, prompt, send, with_tools=True):
        asked.append(with_tools)
        if with_tools:
            raise type("EmptyLLMResponseError", (Exception,), {})("no content")
        return '{"unit_price": 3.9, "work": "7.80 / 2"}', 5, 2, {"agent": "Acknowledgement reader", "agent_calls": 1, "without_tool": True}
    monkeypatch.setattr(crew, "ON", True)
    monkeypatch.setattr(crew, "ask", ask)
    ans, usage = model.read_ack("Pedals 400 pcs at USD 7.80 per pair confirmed.", 400, 7)
    assert ans == {"unit_price": 3.9} and asked == [True, False] and usage["without_tool"] and not usage["fallback"]


def test_token_use_counts_each_model_action_per_line_and_against_the_budget(tmp_path, monkeypatch):
    from lookagain import trace, safety
    recs = [{"kind": "model", "name": "match_lines", "input_tokens": 900, "output_tokens": 1100, "lines": list(range(20))},
            {"kind": "model", "name": "match_lines", "input_tokens": 100, "output_tokens": 100, "lines": [21], "fallback": True},
            {"kind": "model", "name": "ask_card", "input_tokens": 1500, "output_tokens": 500, "line": 7},
            {"kind": "step", "name": "submit_order"}]
    monkeypatch.setattr(trace, "read", lambda run: recs)
    u = trace.token_use("x")
    m = u["by_action"]["match_lines"]
    assert (m["calls"], m["input"], m["output"], m["lines"], m["per_line"], m["stand_in"]) == (2, 1000, 1200, 21, 105, 1)
    assert u["by_action"]["ask_card"]["per_line"] == 2000
    assert u["total"] == 4200 and u["budget"] == safety.MAX_TOKENS_PER_RUN


def test_the_answer_shape_sent_to_the_model_has_one_sample_item():
    from lookagain import model
    fb = {"lines": [{"line": i, "why": "x"} for i in range(20)]}
    assert model.shape(fb) == '{"lines":[{"line":0,"why":"x"}]}'


def test_every_child_workflow_shares_its_runs_trace():
    from lookagain import trace
    root = trace.trace_id("s0-x-120000")
    assert {trace.trace_id(i) for i in ("s0-x-120000-L131", "s0-x-120000-ctb", "s0-x-120000-ctb-R002")} == {root}


def test_spans_wait_while_the_trace_store_is_down(monkeypatch):
    """A record sent while Nasiko's trace store restarted was lost; now it waits and goes later."""
    from lookagain import trace
    calls = []

    class R:
        def __init__(self, ok): self.ok, self.status_code = ok, 200 if ok else 503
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
    from lookagain import trace
    import httpx
    monkeypatch.setattr(trace, "_ENDPOINT", "http://127.0.0.1:9/v1/traces")
    monkeypatch.setattr(trace, "_body", lambda s: s)
    monkeypatch.setattr(httpx, "post", lambda *a, **k: type("R", (), {"status_code": 400, "raise_for_status": lambda self: None})())
    assert trace._post([{"spanId": str(i)} for i in range(250)]) == 250   # counted as done, not put back


def test_crewai_keeps_its_own_record_of_each_task_with_its_usage(monkeypatch, tmp_path):
    """CrewAI's CrewOutput for each task goes to runs/<run>/crewai.jsonl, and CrewAI's own usage
    counts the tokens our model slot reported to it."""
    import json
    from lookagain import config, crew, trace
    monkeypatch.setattr(config, "RUNS", tmp_path)
    monkeypatch.setenv("LA_MODEL", "stand-in")
    (tmp_path / "zz-crew").mkdir()   # the run's folder, made by the harness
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
    db.execute("CREATE TABLE orders (id INTEGER, world TEXT, qty INTEGER)")
    db.execute("CREATE TABLE delivery (order_id INTEGER, received INTEGER)")
    db.executemany("INSERT INTO orders VALUES (?,?,?)", [(1, "w1", 5), (2, "w2", 7)])
    db.executemany("INSERT INTO delivery VALUES (?,?)", [(1, 5), (2, 0)])
    out = pack_records.supplier(db, "w1")
    assert out["orders"] == [{"id": 1, "world": "w1", "qty": 5}] and out["delivery"] == [{"order_id": 1, "received": 5}]
