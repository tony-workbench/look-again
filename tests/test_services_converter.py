"""The fal converter spends money on every call: what it refuses, caps and logs. fal itself is stood in for."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from lookagain import claude_program, fal_openai, model_routes

ASK = {"messages": [{"role": "user", "content": "what the note says"}]}


@pytest.fixture
def converter(monkeypatch):
    fal_openai.LIMITS.clear()
    fal_openai._SECRET.clear()
    monkeypatch.setattr(model_routes, "fal_key", lambda: "fal-test")
    c = TestClient(fal_openai.app)
    c.headers["authorization"] = f"Bearer {fal_openai.secret()}"
    c.asked = []

    def fal_reply(system, prompt, name, max_tokens=8000):
        c.asked.append(max_tokens)
        return model_routes.Reply("{}", 12, 3, 4, 2, name, "length" if max_tokens == 50 else "stop")

    monkeypatch.setattr(model_routes, "fal_reply", fal_reply)
    yield c
    fal_openai.LIMITS.clear()


def ask(c, **more):
    return c.post("/v1/chat/completions", json=ASK | more)


def test_one_call_cannot_ask_for_more_than_the_limit(converter):
    assert ask(converter, max_tokens=1_000_000).status_code == 200
    assert ask(converter, max_tokens=50).status_code == 200
    assert converter.asked == [fal_openai.MAX_TOKENS, 50]


def test_calls_a_minute_are_limited(converter, monkeypatch):
    monkeypatch.setitem(fal_openai.LIMITS.most, "call", 2)
    codes = [ask(converter) for _ in range(3)]
    assert [r.status_code for r in codes] == [200, 200, 429] and len(converter.asked) == 2
    assert int(codes[2].headers["retry-after"]) > 0


def test_a_wrong_body_is_422_and_never_reaches_fal(converter):
    for body in ({}, {"messages": []}, {"messages": ["hi"]}, {"messages": [{"role": "king", "content": "x"}]}, []):
        r = converter.post("/v1/chat/completions", json=body)
        assert r.status_code == 422 and r.json()["error"]["code"] == "BAD_FIELD", body
    assert ask(converter, max_tokens=-1).status_code == 422
    assert not converter.asked


def test_wrong_secrets_are_slowed_down(converter):
    wrong = {"authorization": "Bearer nope"}
    codes = [converter.get("/v1/models", headers=wrong).status_code for _ in range(21)]
    assert codes == [401] * 20 + [429]
    assert converter.get("/v1/models").status_code == 200  # the right one still works


@pytest.mark.parametrize(
    ("upstream", "status", "code"), [(402, 402, "OUT_OF_QUOTA"), (500, 502, "UPSTREAM_500"), (429, 502, "UPSTREAM_429")]
)
def test_an_upstream_error_keeps_its_status_and_not_its_text(converter, monkeypatch, upstream, status, code):
    def fail(*a, **k):
        req = httpx.Request("POST", "https://fal.example")
        raise httpx.HTTPStatusError("x", request=req, response=httpx.Response(upstream, request=req, text="the note"))

    monkeypatch.setattr(model_routes, "fal_reply", fail)
    r = ask(converter)
    assert r.status_code == status and r.json()["error"]["code"] == code and "the note" not in r.text


def test_the_log_has_the_tokens_and_the_trace_but_no_prompt_and_no_key(converter, capsys):
    tp = "00-" + "a" * 32 + "-" + "b" * 16 + "-01"
    converter.post("/v1/chat/completions", json=ASK, headers={"traceparent": tp})
    err = capsys.readouterr().err
    row = next(json.loads(x) for x in err.splitlines() if '"fal_call"' in x)
    assert row["trace"] == "a" * 32 and row["tokens"]["total_tokens"] == 15
    assert "what the note says" not in err and "fal-test" not in err and fal_openai.secret() not in err


def test_cached_and_thinking_tokens_and_a_cut_answer_are_passed_on(converter):
    whole, cut = ask(converter).json(), ask(converter, max_tokens=50).json()
    assert whole["usage"]["prompt_tokens_details"] == {"cached_tokens": 4}
    assert whole["usage"]["completion_tokens_details"] == {"reasoning_tokens": 2}
    assert whole["choices"][0]["finish_reason"] == "stop" and cut["choices"][0]["finish_reason"] == "length"
    assert '"finish_reason": "length"' in ask(converter, max_tokens=50, stream=True).text


@pytest.fixture
def claude(converter, monkeypatch):
    """The converter with a claude-* model: it asks the program, and needs no fal key."""
    monkeypatch.setattr(fal_openai, "MODEL", "claude-test-1")
    monkeypatch.setattr(fal_openai, "CLAUDE", True)
    for name in ("FAL_KEY", "FAL_KEY_B64"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(claude_program, "find", lambda: "/a/claude")
    monkeypatch.setattr(model_routes, "fal_reply", lambda *a, **k: pytest.fail("fal was asked"))
    return converter


def test_a_claude_model_is_answered_by_the_program(claude, monkeypatch):
    asked = []
    monkeypatch.setattr(claude_program, "reply", lambda *a: asked.append(a) or model_routes.Reply("{}", 40, 15))
    r = claude.post("/v1/chat/completions", json=ASK | {"model": "claude-test-1"})
    assert r.status_code == 200 and r.json()["usage"]["total_tokens"] == 55
    assert asked[0][2] == "claude-test-1" and claude.get("/health").json()["model_from"] == "claude-cli"
    assert claude.get("/health").json()["service"] == "converter"  # scripts/nasiko.sh looks for it


@pytest.mark.parametrize(
    ("category", "status", "code"),
    [("quota", 402, "OUT_OF_QUOTA"), ("key", 503, "NOT_SIGNED_IN"), ("rate", 429, "UPSTREAM_429"), (None, 502, None)],
)
def test_what_the_program_says_is_passed_on_as_a_status(claude, monkeypatch, category, status, code):
    def fail(*a):
        raise model_routes.ServiceError("the note", category=category)

    monkeypatch.setattr(claude_program, "reply", fail)
    r = claude.post("/v1/chat/completions", json=ASK | {"model": "claude-test-1"})
    assert r.status_code == status and r.json()["error"]["code"] == (code or "UPSTREAM_FAILED")
    assert "the note" not in r.text


def test_without_the_program_the_converter_says_so(claude, monkeypatch):
    monkeypatch.setattr(claude_program, "find", lambda: None)
    r = claude.post("/v1/chat/completions", json=ASK | {"model": "claude-test-1"})
    assert r.status_code == 503 and r.json()["error"]["code"] == "NO_CLAUDE_PROGRAM"
