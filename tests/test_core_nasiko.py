"""Nasiko's LLM router and MCP gateway, and the converter for fal.ai (no services: HTTP is faked)."""

import json

import pytest

from lookagain import config, model, trace
from lookagain.settings import SettingError


@pytest.fixture(autouse=True)
def no_token_files_left():
    yield
    for name in ("nasiko-llm.json", "nasiko-mcp.json"):
        config.secret_file(name).unlink(missing_ok=True)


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

    config.secret_file("nasiko-llm.json").write_text(json.dumps({"agent_id": "a1", "token": token}))


def test_the_nasiko_provider_needs_the_switch_and_a_token(monkeypatch):
    from lookagain import config

    monkeypatch.setenv("LA_MODEL", "gemini-4-hydrogen")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("NASIKO_LLM_TOKEN", raising=False)
    monkeypatch.setenv("LA_MODEL_VIA", "nasiko")
    config.secret_file("nasiko-llm.json").unlink(missing_ok=True)
    with pytest.raises(SettingError, match="NASIKO_LLM_TOKEN"):  # switched on, but no token yet
        model.provider()
    _nasiko_llm_file()
    assert model.provider() == "nasiko"
    monkeypatch.setenv("LA_MODEL_VIA", "fal")
    monkeypatch.delenv("FAL_KEY", raising=False)
    monkeypatch.delenv("FAL_KEY_B64", raising=False)
    with pytest.raises(SettingError, match="FAL_KEY"):  # the file alone does not switch it on
        model.provider()


def test_the_nasiko_provider_posts_openai_chat_with_the_token_and_reads_usage(monkeypatch):
    import httpx

    _nasiko_llm_file("tok-llm")
    monkeypatch.setenv("LA_MODEL", "gemini-4-hydrogen")
    monkeypatch.setenv("NASIKO_URL", "http://nasiko.test:8080/")
    sent = {}

    def post(url, headers, timeout, json):
        sent.update(url=url, headers=headers, json=json)
        return _Resp(
            {
                "choices": [{"message": {"role": "assistant", "content": '{"unit_price": 1}'}}],
                "usage": {"prompt_tokens": 81, "completion_tokens": 7},
            }
        )

    monkeypatch.setattr(httpx, "post", post)
    text, tin, tout, *_ = model._nasiko("hello", traceparent="00-" + "a" * 32 + "-" + "b" * 16 + "-01")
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

    def fake(prompt, traceparent=None, **_):
        seen.append(traceparent)
        return '{"unit_price": 0.0385, "work": "0.0385"}', 10, 3

    monkeypatch.setattr(model, "_nasiko", fake)

    def ask_in_a_thread(task, prompt, send, with_tools=True):  # the crew may run the model call in a thread of its own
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
    assert seen == [trace.traceparent("run-7")]  # a child workflow belongs to its parent's trace
    assert seen[0].split("-")[1] == trace.trace_id("run-7")
    assert seen[0].split("-")[2] == trace._sid("run-7", "boot", trace.BOOT)  # under this worker boot's span
    assert trace.traceparent() is None  # outside an activity: no trace named


def test_a_failed_nasiko_call_still_falls_back(monkeypatch):
    monkeypatch.setattr(model, "WAITS", (0.0,))
    import httpx

    from lookagain import crew

    _nasiko_llm_file()
    monkeypatch.setenv("LA_MODEL", "gemini-4-hydrogen")
    monkeypatch.setenv("LA_MODEL_VIA", "nasiko")
    monkeypatch.setattr(crew, "ON", False)

    def down(prompt, **_):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(model, "_nasiko", down)
    ans, usage = model.read_ack("Confirmed at USD 12.40 each.")
    assert usage["fallback"] is True and usage["error"] == "ConnectError" and ans == {"unit_price": 12.4}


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
            return _Resp(
                {"jsonrpc": "2.0", "id": json["id"], "result": {"serverInfo": {"name": "MCP Gateway"}}},
                headers={"content-type": "application/json", "mcp-session-id": "s1"},
            )
        if m == "tools/list":
            return _Resp({"jsonrpc": "2.0", "id": json["id"], "result": {"tools": [{"name": n} for n in self.tools]}})
        if m == "tools/call":
            return _Resp(
                {
                    "jsonrpc": "2.0",
                    "id": json["id"],
                    "result": {"content": [{"type": "text", "text": '{"rows": [{"line": 30}]}'}]},
                }
            )
        return _Resp({})


def _gateway_file(prefix="a096c18bc25442a5"):
    from lookagain import config

    config.secret_file("nasiko-mcp.json").write_text(json.dumps({"prefix": prefix, "token": "tok-mcp"}))


def _no_gateway_file():
    from lookagain import config

    config.secret_file("nasiko-mcp.json").unlink(missing_ok=True)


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
    assert m.via == "nasiko" and m.tools() == ["read_cypher", "get_schema"]  # the prefix stripped
    with trace.for_instance("run-9"):
        assert m.read("MATCH (n) RETURN n.line AS line") == [{"line": 30}]
    call = gw.calls[-1]
    assert call["url"] == "http://nasiko.test:8080/api/mcp" and call["headers"]["Authorization"] == "Bearer tok-mcp"
    assert call["body"]["params"]["name"] == f"{p}__read_cypher"
    assert call["headers"]["traceparent"] == trace.traceparent("run-9")
    assert call["headers"]["Mcp-Session-Id"] == "s1"
    with pytest.raises(PermissionError):  # nothing but the two reads is ever called
        m.call("nasiko_connect_toolkit", {"toolkit": "gmail"})
    _no_gateway_file()


@pytest.mark.parametrize(
    "extra", ["a096c18bc25442a5__write_cypher", "0123456789abcdef__send_email", "nasiko_call_tool"]
)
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
    monkeypatch.setenv("LA_MEMORY_VIA", "nasiko")  # asked for by name: no silent fallback
    with pytest.raises(httpx.ConnectError):
        memory.Memory()
    _no_gateway_file()
    monkeypatch.delenv("LA_MEMORY_VIA")
    assert memory.default_via() == "direct"


def test_the_fal_converter_speaks_openai_and_needs_its_secret(monkeypatch):
    from fastapi.testclient import TestClient

    from lookagain import fal_openai, model_routes

    monkeypatch.setattr(model_routes, "fal_key", lambda: "fal-test")
    got = {}

    def fal_reply(system, prompt, name, max_tokens=8000):
        got.update(system=system, prompt=prompt, name=name, max_tokens=max_tokens)
        return model_routes.Reply('{"ok": true}', 120, 30)

    monkeypatch.setattr(model_routes, "fal_reply", fal_reply)
    c = TestClient(fal_openai.app)
    secret = fal_openai.secret()
    assert oct(fal_openai.SECRET_FILE.stat().st_mode)[-3:] == "600"
    assert c.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "x"}]}).status_code == 401
    assert c.get("/v1/models", headers={"Authorization": "Bearer wrong"}).status_code == 401
    h = {"Authorization": f"Bearer {secret}"}
    assert [m["id"] for m in c.get("/v1/models", headers=h).json()["data"]] == [fal_openai.MODEL]
    r = c.post(
        "/v1/chat/completions",
        headers=h,
        json={
            "model": fal_openai.MODEL,
            "max_tokens": 900,
            "messages": [
                {"role": "system", "content": "be exact"},
                {"role": "user", "content": [{"type": "text", "text": "hi"}]},
            ],
        },
    )
    body = r.json()
    assert r.status_code == 200 and body["choices"][0]["message"]["content"] == '{"ok": true}'
    assert body["usage"] == {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150}
    assert got == {"system": "be exact", "prompt": "hi", "name": fal_openai.MODEL, "max_tokens": 900}
    other = c.post(
        "/v1/chat/completions",
        headers=h,
        json={"model": "some-other-model", "messages": [{"role": "user", "content": "x"}]},
    )
    assert other.status_code == 404  # the secret cannot spend on another model
    s = c.post("/v1/chat/completions", headers=h, json={"stream": True, "messages": [{"role": "user", "content": "x"}]})
    assert '"total_tokens": 150' in s.text and s.text.rstrip().endswith("data: [DONE]")
    assert "fal-test" not in c.get("/health").text


def test_nasiko_readback_splits_router_cost_and_gateway_requests_by_kill_and_boot(monkeypatch):
    import base64

    from lookagain import nasiko

    inst, boots, kill = "r-1", ["b1", "b2"], 1796734400.0
    enc = lambda raw: base64.b64encode(f"Span:{raw}".encode()).decode()  # noqa: E731
    b1, b2 = trace._sid(inst, "boot", "b1"), trace._sid(inst, "boot", "b2")
    spans = {
        "r1": {
            "id": enc("q1"),
            "span_id": "q1",
            "name": "request",
            "parent_id": enc(b1),
            "start_time": "2026-12-08T12:53:10Z",
        },
        "c1": {
            "id": enc("c1"),
            "span_id": "c1",
            "name": "gen_ai.chat",
            "parent_id": enc("q1"),
            "model": "gemini-4-hydrogen",
            "provider": "look-again-fal-converter",
            "input_tokens": 817,
            "output_tokens": 429,
            "start_time": "2026-12-08T12:53:10Z",
        },
        "r2": {
            "id": enc("q2"),
            "span_id": "q2",
            "name": "request",
            "parent_id": enc(b2),
            "start_time": "2026-12-08T12:53:30Z",
        },
        "c2": {
            "id": enc("c2"),
            "span_id": "c2",
            "name": "gen_ai.chat",
            "parent_id": enc("q2"),
            "model": "gemini-4-hydrogen",
            "provider": "look-again-fal-converter",
            "input_tokens": 817,
            "output_tokens": 750,
            "start_time": "2026-12-08T12:53:30Z",
        },
        "r3": {
            "id": enc("q3"),
            "span_id": "q3",
            "name": "request",
            "parent_id": enc(b2),
            "start_time": "2026-12-08T12:53:31Z",
        },
    }
    details = {
        "c1": {"cost_summary": {"total": {"cost": 0.004444}}},
        "c2": {"cost_summary": {"total": {"cost": 0.006851}}},
        "q1": {"attributes": {"http": {"route": "POST /v1/chat/completions"}}},
        "q2": {"attributes": {"http": {"route": "POST /v1/chat/completions"}}},
        "q3": {"attributes": {"http": {"route": "POST /api/mcp"}}},
    }
    monkeypatch.setattr(nasiko, "span_detail", lambda tid, sid, tok: details.get(sid, {}))
    kill = nasiko._epoch("2026-12-08T12:53:20Z")
    out = nasiko.nasiko_side("t", {"data": {"trace": {"span_lookup": spans}}}, "tok", inst, boots, [kill])
    r = out["router"]
    assert r["all"] == {
        "calls": 2,
        "input_tokens": 1634,
        "output_tokens": 1179,
        "cost_usd": 0.011295,
        "unpriced_calls": 0,
    }
    assert r["before_kill"]["cost_usd"] == 0.004444 and r["after_kill"]["output_tokens"] == 750
    assert r["by_boot"]["b1"]["calls"] == 1 and r["by_boot"]["b2"]["cost_usd"] == 0.006851
    assert r["models"] == ["look-again-fal-converter/gemini-4-hydrogen"]
    assert out["gateway_requests"] == {"all": 1, "before_kill": 0, "after_kill": 1, "by_boot": {"b2": 1}}
    assert out["server_requests"] == {"POST /v1/chat/completions": 2, "POST /api/mcp": 1}


def test_the_crews_search_reads_only_the_po_of_the_task(monkeypatch):
    from lookagain import crew, memory

    seen = []
    monkeypatch.setattr(
        memory, "Memory", lambda: type("M", (), {"search": lambda self, po, w, k: seen.append(po) or []})()
    )
    with trace.for_instance("i", "PO-OURS"):
        tool = crew.tools()[0]
    tool._run(words="battery", po="PO-SOMEONE-ELSE")  # a PO the model names is ignored
    assert seen == ["PO-OURS"]


def test_the_fal_converter_refuses_everyone_when_its_secret_is_too_short(monkeypatch):
    from fastapi.testclient import TestClient

    from lookagain import fal_openai

    monkeypatch.setattr(fal_openai, "_SECRET", [""])
    c = TestClient(fal_openai.app)
    assert c.get("/v1/models", headers={"Authorization": "Bearer "}).status_code == 401
