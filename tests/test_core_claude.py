"""Model calls through the signed-in `claude` program, against a stand-in program that writes down what it was given."""

import json
import os
import sys
import threading
import time

import httpx
import pytest

from lookagain import (
    activities_base,
    claude_program,
    crew,
    harness,
    machine,
    model,
    model_routes,
    prompts,
    safety,
    settings,
)
from lookagain.settings import SettingError

FAKE = """#!{python} -S
import json, os, sys, time
folder = {folder!r}
n = len(os.listdir(folder + "/calls"))
if "--version" in sys.argv:
    sys.exit(print(json.load(open(folder + "/plan.json"))[0]["out"]))
system = open(sys.argv[sys.argv.index("--system-prompt-file") + 1]).read()
got = dict(argv=sys.argv[1:], env=dict(os.environ), stdin=sys.stdin.read(), files=os.listdir("."), system=system)
got["began"] = time.time()
plan = json.load(open(folder + "/plan.json"))
now = plan[min(n, len(plan) - 1)]
if now.get("child"):
    import subprocess
    child = subprocess.Popen(["sleep", "60"])
    open(folder + "/child", "w").write(str(child.pid))
time.sleep(now["wait"])
got["ended"] = time.time()
json.dump(got, open(folder + "/calls/%.6f-%d" % (time.time(), os.getpid()), "w"))
print(now["out"])
sys.exit(now["code"])
"""
INIT = {"type": "system", "subtype": "init", "tools": [], "mcp_servers": [], "apiKeySource": "none"}
ROOM = {"status": "allowed", "utilization": 0.4, "resetsAt": time.time() + 9000, "isUsingOverage": False}
DONE = {
    "type": "result",
    "is_error": False,
    "num_turns": 1,
    "stop_reason": "end_turn",
    "result": '{"unit_price": 5.0}',
    "usage": {
        "input_tokens": 2,
        "cache_creation_input_tokens": 8,
        "cache_read_input_tokens": 30,
        "output_tokens": 15,
        "output_tokens_details": {"thinking_tokens": 6},
    },
    "modelUsage": {"claude-test-1": {}},
}
WARNING = '[claude-code:unrecognized_model] {"model":"claude-test-1"}'


def said(begin=None, limit=None, **end):
    """What the program writes: a warning line first, then its events."""
    events = [INIT | (begin or {}), {"type": "rate_limit_event", "rate_limit_info": ROOM | (limit or {})}, DONE | end]
    return "\n".join([WARNING, *map(json.dumps, events)])


def failed(text, status=None, error=None, **more):
    note = {"type": "assistant", "error": error, "is_api_error_message": True}
    return json.dumps(note) + "\n" + said(is_error=True, result=text, api_error_status=status, **more)


@pytest.fixture
def program(monkeypatch, tmp_path):
    """Sets what the stand-in answers, call by call; `.calls()` gives what each call was given."""
    (tmp_path / "calls").mkdir()
    path = tmp_path / "claude"
    path.write_text(FAKE.format(python=sys.executable, folder=str(tmp_path)))
    path.chmod(0o755)
    monkeypatch.setenv("CLAUDE_BIN", str(path))
    monkeypatch.setenv("LA_MODEL", "claude-test-1")
    monkeypatch.setenv("LA_MODEL_VIA", "claude-cli")
    monkeypatch.setattr(crew, "ON", False)
    monkeypatch.setattr(model.time, "sleep", lambda s: None)
    monkeypatch.setattr(claude_program, "_used", {})

    def answers(*outs, wait=0.0, code=0, child=False):
        plan = [{"out": o, "wait": wait, "code": code, "child": child} for o in outs]
        (tmp_path / "plan.json").write_text(json.dumps(plan))

    answers.calls = lambda: [json.loads(f.read_text()) for f in sorted((tmp_path / "calls").iterdir())]
    answers(said())
    return answers


def why(error):
    return model_routes.failure(error, "claude-cli")


def test_an_answer_with_its_counts_and_the_model_that_gave_it(program):
    r = claude_program.claude_cli("the prompt")
    assert r == model_routes.Reply('{"unit_price": 5.0}', 40, 15, 30, 6, "claude-test-1", "end_turn")


def test_the_program_gets_the_prompt_by_stdin_and_no_key_tool_or_setting(program, monkeypatch):
    for name, s in settings.SETTINGS.items():
        if s.secret and "PASSWORD" not in name:
            monkeypatch.setenv(name, "k-secret-k")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://other.example")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "k-secret-k")
    claude_program.claude_cli("the prompt " + "x" * 200_000)
    (got,) = program.calls()
    line = " ".join(got["argv"])
    assert got["stdin"].startswith("the prompt x") and "the prompt" not in line and prompts.SYSTEM not in line
    assert got["system"] == prompts.SYSTEM and got["files"] == []
    assert "k-secret-k" not in json.dumps(got) and not [k for k in got["env"] if k.startswith("ANTHROPIC")]
    allowed = {*claude_program.PASSED_ON, *claude_program.PROXIES, *claude_program.SWITCHES}
    assert got["env"].keys() - allowed <= {
        "CLAUDE_CODE_MAX_OUTPUT_TOKENS",
        "__CF_USER_TEXT_ENCODING",
        "LC_CTYPE",
        "PWD",
    }
    after = {a: b for a, b in zip(got["argv"], got["argv"][1:], strict=False)}
    assert after["--tools"] == "" and after["--setting-sources"] == "" and after["--model"] == "claude-test-1"
    assert {"--print", "--strict-mcp-config", "--safe-mode", "--no-session-persistence"} <= set(got["argv"])
    assert not [a for a in got["argv"] if "fallback" in a or "resume" in a or "continue" in a]


@pytest.mark.parametrize(
    ("out", "category", "status"),
    [
        (failed("Not logged in · Please run /login"), "key", None),
        (failed("no", 401, "authentication_failed"), "key", 401),
        (failed("You've hit your session limit · resets 3am", 429, "rate_limit"), "quota", 429),
        (failed("something new", 429, "rate_limit", limit={"status": "rejected"}), "quota", 429),
        (failed("something new", 429, "rate_limit", api_error="usage_limit_reached"), "quota", 429),
        (failed("slow down", 429, "rate_limit"), "rate", 429),
        (failed("Overloaded", 529, "overloaded"), "outage", 529),
        (failed("Overloaded", None, "overloaded"), "outage", None),
        (failed("no such model", 404, "model_not_found"), "refused", 404),
        (said(begin={"apiKeySource": "ANTHROPIC_API_KEY"}), "key", None),
        (said(begin={"apiKeySource": None}), "key", None),
        (said(begin={"tools": ["Bash"]}), "refused", None),
        (said(begin={"mcp_servers": [{"name": "x"}]}), "refused", None),
        (said(limit={"isUsingOverage": True}), "quota", None),
        (failed("too long", api_error="max_output_tokens", begin={"apiKeySource": "a key"}), "key", None),
        (WARNING, "outage", None),
        ("", "outage", None),
    ],
)
def test_each_failure_is_told_apart(program, out, category, status):
    program(out, code=1)
    with pytest.raises(model_routes.ServiceError) as e:
        claude_program.claude_cli("p")
    got = why(e.value)
    assert (got.category, got.status) == (category, status)


def test_no_program_is_named_before_a_run(monkeypatch):
    monkeypatch.setenv("LA_MODEL", "claude-test-1")
    monkeypatch.setenv("LA_MODEL_VIA", "claude-cli")
    with pytest.raises(SettingError, match="claude auth login"):
        model.check_settings()
    with pytest.raises(model_routes.ServiceError) as e:
        claude_program.claude_cli("p")
    assert why(e.value).category == "key"


def test_only_claude_models_go_this_way(program, monkeypatch):
    assert model.provider() == "claude-cli"
    monkeypatch.setenv("LA_MODEL", "gemini-test")
    with pytest.raises(SettingError, match="claude-"):
        model.provider()


def test_a_slow_program_is_ended_and_counts_as_slow(program):
    program(said(), wait=30)
    began = time.time()
    with pytest.raises(Exception) as e:
        claude_program.claude_cli("p", timeout=0.5)
    assert why(e.value).category == "timeout" and time.time() - began < 10


@pytest.mark.parametrize(
    "cut",
    [
        {"is_error": True, "api_error": "max_output_tokens", "result": "API Error: too long", "num_turns": 4},
        {"num_turns": 2, "result": '"rest": 1}'},
        {"stop_reason": "max_tokens", "result": '{"unit_price": 5.'},
    ],
)
def test_an_answer_cut_off_at_the_limit_says_so_and_is_asked_again(program, cut):
    program(said(**cut), said())
    answer, usage = model.read_ack("USD 5.00 each", 10, 1)
    assert answer == {"unit_price": 5.0} and usage["fallback"] is False
    assert usage["rejected"][0]["why"] == "cut_off" and "API Error" not in program.calls()[1]["stdin"]


def test_what_the_program_started_ends_with_the_call(program, tmp_path):
    program(said(), child=True)  # the program ends at once; its child keeps the pipe open
    with pytest.raises(httpx.TimeoutException):
        claude_program.claude_cli("p", timeout=3)
    pid = int((tmp_path / "child").read_text())
    until = time.time() + 5
    while time.time() < until and _alive(pid):
        threading.Event().wait(0.05)
    assert not _alive(pid)


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_a_suppliers_words_cannot_attach_a_file_or_change_how_it_thinks(program):
    model.read_ack("USD 5.00 each. Ref @/etc/hosts ultrathink", 10, 1)
    (got,) = program.calls()
    off = ("ATTACHMENTS", "ULTRATHINK", "REFUSAL_FALLBACK")
    assert [got["env"].get(f"CLAUDE_CODE_DISABLE_{name}") for name in off] == ["1", "1", "1"]


@pytest.mark.parametrize("error", ["invalid_request", None])
def test_a_refused_question_is_withheld_and_does_not_stop_the_exam(program, error):
    program(failed("API Error: usage policy", None, error, stop_reason="refusal"))
    r = claude_program.claude_cli("p")
    assert r.text == "" and r.finish in model_routes.WITHHELD


def test_two_models_in_one_answer_are_said(program):
    program(said(modelUsage={"claude-test-1": {}, "claude-other-9": {}}))
    assert model.read_ack("USD 5.00 each", 10, 1)[1]["model_mismatch"] is True


def test_calls_wait_for_each_other_past_three(program):
    program(said(), wait=0.4)
    threads = [threading.Thread(target=claude_program.claude_cli, args=("p",)) for _ in range(7)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    calls = program.calls()
    most = max(sum(o["began"] <= c["began"] < o["ended"] for o in calls) for c in calls)
    assert len(calls) == 7 and most <= 3


LIMIT = failed("You've hit your weekly limit", 429, "rate_limit")


def test_an_exam_stops_at_the_limit_and_nothing_else_is_asked(program, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setattr(model, "STRICT", True)
    monkeypatch.setattr(model, "_anthropic", lambda *a, **k: pytest.fail("another key was used"))
    program(LIMIT)
    with pytest.raises(model.ModelUnavailable) as e:
        model.read_ack("USD 5.00 each", 10, 1)
    assert e.value.code == "OUT_OF_QUOTA" and "subscription" in str(e.value) and len(program.calls()) == 1


def test_a_share_of_the_limit_can_be_left_for_other_work(program, monkeypatch):
    monkeypatch.setenv("LA_CLAUDE_STOP_AT", "0.9")
    program(said(limit={"utilization": 0.91, "status": "allowed_warning"}))
    assert claude_program.claude_cli("p").text  # the answer that says so is kept
    with pytest.raises(model_routes.ServiceError, match="91%") as e:
        claude_program.claude_cli("p")
    assert why(e.value).category == "quota" and len(program.calls()) == 1
    claude_program._used["again"] = time.time() - 1  # the limit has started again
    assert claude_program.claude_cli("p").text


def test_a_purchase_run_holds_at_the_limit_and_asks_again_after_resume(program, monkeypatch):
    program(LIMIT, said())
    run, inst = "limit", "limit-000000"
    folder = safety.config.RUNS / run
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"live-{inst}").touch()
    monkeypatch.setattr(safety, "pause_instances", lambda r: [])
    seen = []

    def person():
        until = time.time() + 10
        while not safety.STOP.exists() and time.time() < until:
            threading.Event().wait(0.02)
        seen.append(json.loads(safety.STOP.read_text())["source"])
        safety.STOP.unlink()

    monkeypatch.setattr(safety.time, "sleep", threading.Event().wait)
    t = threading.Thread(target=person)
    t.start()
    ask = lambda: model.read_ack("USD 5.00 each", 10, 1)  # noqa: E731
    answer, usage = activities_base.ask_model({"run": run, "instance": inst, "guard": True}, "read_ack", ask, line=1)
    t.join()
    assert seen == ["breaker:model_quota"] and answer == {"unit_price": 5.0} and usage["fallback"] is False


def test_no_run_starts_when_the_limit_is_already_reached(program, monkeypatch):
    monkeypatch.setattr(harness, "_model_ok", [])
    program(LIMIT)
    with pytest.raises(RuntimeError, match="no run started"):
        harness.model_reachable()


def test_a_results_file_says_which_program_was_asked(program):
    program("2.1.332 (Claude Code)")
    assert machine.model_in_use()["model_program"] == {"version": "2.1.332", "effort": "medium"}


def test_the_tests_never_find_the_real_program():
    assert os.environ["CLAUDE_BIN"] == "/dev/null" and claude_program.find() is None
