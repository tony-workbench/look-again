"""Model calls: which service, what is recorded per request, what is tried again and what is refused."""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from lookagain import (
    activities_approve,
    activities_base,
    budget,
    crew,
    machine,
    model,
    model_checks,
    model_routes,
    prompts,
    safety,
    settings,
    text_numbers,
    trace,
)
from lookagain.redact import redact
from lookagain.settings import SettingError

LINES = [
    {
        "line": n,
        "mpn": f"M{n}",
        "part": "screw",
        "qty": 100,
        "offers": [
            {"dist": "dk", "unit_price": 1.0, "stock": 900, "lead_weeks": 0, "packaging": "Carton", "moq": 1},
            {"dist": "alt", "unit_price": 2.0, "stock": 900, "lead_weeks": 0, "packaging": "Carton", "moq": 1},
        ],
    }
    for n in (1, 2, 3)
]


@pytest.fixture
def ask(monkeypatch):
    """Answers for the model, in order; an exception in the list is raised."""
    for name in ("LA_MODEL_VIA", *model._JOB_SETTING.values()):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LA_MODEL", "gemini-test")
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setattr(crew, "ON", False)
    waits, asked = [], []
    monkeypatch.setattr(model.time, "sleep", waits.append)

    def answers(*replies):
        left = iter(replies)

        def gemini(prompt, **options):
            asked.append((prompt, options))
            r = next(left)
            if isinstance(r, Exception):
                raise r
            return r if isinstance(r, tuple) else (json.dumps(r) if isinstance(r, dict) else r, 10, 5)

        monkeypatch.setattr(model, "_gemini", gemini)
        return asked

    answers.waits, answers.asked = waits, asked
    return answers


def status(code, text="no"):
    req = httpx.Request("POST", "https://model.example")
    return httpx.HTTPStatusError("x", request=req, response=httpx.Response(code, request=req, text=text))


def said(*rows):
    return {"lines": [{"line": n, "dist": d, "why": w} for n, d, w in rows]}


def reasons(answer):
    return {a["line"]: a["why"] for a in answer["lines"]}


# --- what is kept, asked again and refused --------------------------------------------------


def test_only_the_bad_line_is_asked_again_and_the_good_ones_are_kept(ask):
    ask(said((1, "dk", "good"), (2, "dk", "costs 777"), (3, "alt", "good")), said((2, "dk", "better")))
    answer, usage = model.match_lines(LINES)
    assert reasons(answer) == {1: "good", 2: "better", 3: "good"} and usage["fallback"] is False
    second = ask.asked[1][0]
    assert '"line":2,' in second and '"line":1,' not in second and "777" in second
    assert [r["why"] for r in usage["rejected"]] == ["invented_number"] and "fallback_lines" not in usage


def test_a_line_that_stays_bad_gets_the_plain_reason_alone(ask):
    ask(said((1, "dk", "good"), (2, "nobody", "x"), (3, "dk", "good")), said((2, "nobody", "x")))
    answer, usage = model.match_lines(LINES)
    assert reasons(answer)[1] == "good" and reasons(answer)[2].startswith("Authorized stock covers 100")
    assert usage["fallback"] is False and usage["fallback_lines"] == [2]


@pytest.mark.parametrize(
    ("reply", "code"),
    [
        ("no json here", "not_json"),
        ("", "empty"),
        ({"rows": []}, "wrong_shape"),
        (said((1, "dk", "a"), (1, "dk", "b"), (2, "dk", "c"), (3, "dk", "d")), "duplicate_line"),
        (said((1, "dk", "a"), (2, "dk", "c"), (3, "dk", "d"), (9, "dk", "e")), None),
        (said((1, "dk", "a"), (2, "dk", "c")), "wrong_lines"),
        (said((1, "maker", "a"), (2, "dk", "c"), (3, "dk", "d")), "unknown_supplier"),
    ],
)
def test_the_record_says_why_an_answer_was_refused(ask, reply, code):
    ask(reply, said((1, "dk", "a"), (2, "dk", "b"), (3, "dk", "c")))
    _, usage = model.match_lines(LINES)
    assert [r["why"] for r in usage.get("rejected", [])] == ([code] if code else [])


def test_an_answer_cut_off_at_the_limit_is_named(ask):
    ask(model.Reply('{"title": "Line', 10, 8000, finish="length"), {"title": "Line 1", "options": [{"id": "a"}]})
    offer = {"stock": 1, "unit_price": 1.0, "lead_weeks": 0}
    receipt = {"unit_price": 1.0, "ppv": 0}
    line = {"line": 1, "mpn": "M", "qty": 1}
    card, usage = model.ask_card(line, receipt, offer, [{"id": "a", "text": "t"}])
    assert usage["rejected"][0]["why"] == "cut_off" and card["title"] == "Line 1"


def test_a_very_long_note_is_not_sent(ask):
    asked = ask()
    answer, usage = model.read_ack("USD 5.00 each. " + "x" * model.MAX_NOTE_CHARS, 10, 1)
    assert not asked and answer == {"unit_price": 5.0} and usage["fallback"] is True
    assert usage["rejected"][0]["why"] == "note_too_long"


def test_a_history_that_could_not_be_read_is_sent_as_null(ask):
    asked = ask({"title": "Line 1", "options": [{"id": "a"}]})
    offer = {"stock": 1, "unit_price": 1.0, "lead_weeks": 0}
    receipt = {"unit_price": 1.0, "ppv": 0}
    model.ask_card({"line": 1, "mpn": "M", "qty": 1}, receipt, offer, [{"id": "a", "text": "t"}], None)
    assert '"history":null' in asked[0][0]


# --- failures ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "category", "tries"),
    [
        (status(401), "key", 1),
        (status(402), "quota", 1),
        (status(400), "refused", 1),
        (status(502), "outage", 2),
        (httpx.ReadTimeout("slow"), "timeout", 2),
    ],
)
def test_only_a_failure_that_can_pass_is_tried_again(ask, error, category, tries):
    ask(error, error)
    answer, usage = model.read_ack("USD 5.00 each", 10, 1)
    assert len(ask.asked) == usage["attempts"] == tries and ask.waits == [2.0] * (tries - 1)
    assert usage["error_category"] == category and usage["fallback"] is True and answer["unit_price"] == 5.0
    assert usage["error_fix"] and usage["input_tokens"] is None


def test_the_waits_grow(ask, monkeypatch):
    monkeypatch.setattr(model, "RETRIES", 3)
    ask(status(502), status(503), httpx.ReadTimeout("slow"), {"unit_price": 5.0, "work": None})
    answer, usage = model.read_ack("USD 5.00 each", 10, 1)
    assert ask.waits == [2.0, 5.0, 5.0] and usage["fallback"] is False and "error" not in usage
    assert [r.get("category") for r in usage["requests"]] == ["outage", "outage", "timeout", None]
    assert [r.get("waited_ms") for r in usage["requests"]] == [None, 2000, 5000, 5000]


def test_too_many_calls_waits_longer_and_does_not_use_up_the_second_try(ask):
    busy = status(429)
    slow = httpx.HTTPStatusError(
        "x", request=busy.request, response=httpx.Response(429, headers={"retry-after": "40"}, request=busy.request)
    )
    ask(busy, slow, busy, {"unit_price": 9.9, "work": None}, {"unit_price": 5.0, "work": None})
    answer, usage = model.read_ack("USD 5.00 each", 10, 1)
    assert ask.waits == [5.0, 40.0, 30.0] and usage["fallback"] is False and answer["unit_price"] == 5.0
    assert [r.get("category") for r in usage["requests"]] == ["rate", "rate", "rate", None, None]


def test_the_plain_rule_answers_only_after_every_wait_for_a_free_place(ask):
    ask(*[status(429)] * 5)
    _, usage = model.read_ack("USD 5.00 each", 10, 1)
    assert ask.waits == [5.0, 15.0, 30.0, 60.0] and usage["attempts"] == 5
    assert usage["fallback"] is True and usage["error_category"] == "rate"


def test_an_exam_keeps_its_own_waits_for_too_many_calls(ask):
    ask(status(429))
    with model.going_on({}):
        _, usage = model.read_ack("USD 5.00 each", 10, 1)
    assert ask.waits == [] and usage["attempts"] == 1


def test_a_bug_is_never_hidden_behind_the_stand_in(ask):
    ask(KeyError("mine"))
    with pytest.raises(KeyError):
        model.read_ack("USD 5.00 each", 10, 1)


@pytest.mark.parametrize(("code", "name"), [(401, "BAD_KEY"), (402, "OUT_OF_QUOTA")])
def test_an_exam_stops_instead_of_scoring_the_stand_in(ask, monkeypatch, code, name):
    monkeypatch.setattr(model, "STRICT", True)
    ask(status(code))
    with pytest.raises(model.ModelUnavailable) as e:
        model.read_ack("USD 5.00 each", 10, 1)
    assert e.value.code == name


# --- which model answers -------------------------------------------------------------------


def test_one_job_can_have_its_own_model(ask, monkeypatch):
    monkeypatch.setenv("LA_MODEL_READ_ACK", "gemini-other")
    ask({"unit_price": 5.0, "work": None}, {"unit_price": 5.0, "work": None})
    _, usage = model.read_ack("USD 5.00 each", 10, 1)
    assert usage["model"] == "gemini-other" and ask.asked[0][1]["model"] == "gemini-other"
    assert model.check_settings() == dict.fromkeys(prompts.JOBS, "gemini")
    monkeypatch.setenv("LA_MODEL_READ_ACK", "claude-x")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(SettingError, match="ANTHROPIC_API_KEY"):
        model.check_settings()


def test_another_model_answering_is_said(ask):
    ask(model.Reply('{"unit_price": 5.0}', 1, 1, model="gemini-test-0901"))
    assert "model_mismatch" not in model.read_ack("USD 5.00 each", 10, 1)[1]
    ask(model.Reply('{"unit_price": 5.0}', 1, 1, model="something-else"))
    usage = model.read_ack("USD 5.00 each", 10, 1)[1]
    assert usage["model_mismatch"] is True and usage["answered_by"] == "something-else"


# --- the four services -----------------------------------------------------------------------

BODIES = {
    "gemini": {
        "candidates": [{"content": {"parts": [{"text": "{}"}]}, "finishReason": "MAX_TOKENS"}],
        "usageMetadata": {
            "promptTokenCount": 40,
            "candidatesTokenCount": 9,
            "thoughtsTokenCount": 6,
            "cachedContentTokenCount": 30,
        },
        "modelVersion": "m-1",
    },
    "fal": {
        "output": "{}",
        "usage": {
            "prompt_tokens": 40,
            "completion_tokens": 15,
            "prompt_tokens_details": {"cached_tokens": 30},
            "completion_tokens_details": {"reasoning_tokens": 6},
        },
    },
    "nasiko": {
        "choices": [{"message": {"content": "{}"}, "finish_reason": "length"}],
        "usage": {
            "prompt_tokens": 40,
            "completion_tokens": 15,
            "prompt_tokens_details": {"cached_tokens": 30},
            "completion_tokens_details": {"reasoning_tokens": 6},
        },
        "model": "m-1",
    },
    "anthropic": {
        "content": [{"type": "text", "text": "{}"}],
        "stop_reason": "max_tokens",
        "usage": {"input_tokens": 10, "cache_read_input_tokens": 30, "output_tokens": 15}
        | {"output_tokens_details": {"thinking_tokens": 6}},
        "model": "m-1",
    },
}


@pytest.fixture
def service(monkeypatch):
    monkeypatch.setenv("LA_MODEL", "gemini-test")
    for key in ("GEMINI_API_KEY", "FAL_KEY", "NASIKO_LLM_TOKEN", "ANTHROPIC_API_KEY"):
        monkeypatch.setenv(key, "k-secret-k")
    got = {}

    def answer(code, body):
        def post(url, headers=None, timeout=None, json=None, **_):
            got.update(url=url, headers=headers, body=json, timeout=timeout)
            return httpx.Response(code, json=body, request=httpx.Request("POST", url))

        monkeypatch.setattr(httpx, "post", post)
        return got

    return answer


@pytest.mark.parametrize("route", BODIES)
def test_each_service_gives_the_same_facts(service, route):
    got = service(200, BODIES[route])
    r = getattr(model_routes, route)("the prompt", model="m-0", timeout=7)
    assert r.text == "{}" and (r.input_tokens, r.output_tokens, r.cached_tokens) == (40, 15, 30)
    assert r.thinking_tokens == 6
    if route != "fal":  # fal names neither
        assert r.model == "m-1" and r.finish == "length"
    assert "the prompt" in json.dumps(got["body"]) and got["timeout"] == 7


def test_a_question_gemini_blocks_is_an_answer_withheld_not_one_that_is_missing(service):
    service(200, {"promptFeedback": {"blockReason": "PROHIBITED_CONTENT"}, "usageMetadata": {"promptTokenCount": 40}})
    r = model_routes.gemini("p", model="m-0")
    assert r.text == "" and r.finish in model_routes.WITHHELD


@pytest.mark.parametrize("route", BODIES)
def test_no_count_is_none_never_zero(service, route):
    service(200, {k: v for k, v in BODIES[route].items() if not k.startswith("usage")})
    r = getattr(model_routes, route)("p", model="m-0")
    assert (r.input_tokens, r.output_tokens, r.cached_tokens, r.thinking_tokens) == (None, None, None, None)


@pytest.mark.parametrize("route", BODIES)
def test_each_service_failing_is_told_apart(service, route):
    for code, category in ((401, "key"), (429, "rate"), (502, "outage")):
        service(code, {"error": "no"})
        with pytest.raises((httpx.HTTPStatusError, model_routes.ServiceError)) as e:
            getattr(model_routes, route)("p", model="m-0")
        why = model_routes.failure(e.value, route)
        assert why and why.category == category and "k-secret-k" not in why.fix


@pytest.mark.parametrize(
    ("said", "category"),
    [
        ("Your credit balance is too low to access the Anthropic API.", "quota"),
        ("You have reached your specified API usage limits.", "quota"),
        ("You have reached your specified workspace API usage limits.", "quota"),
        ("This organization has been disabled.", "quota"),
        ("messages: text content blocks must be non-empty", "refused"),
    ],
)
def test_an_empty_account_at_anthropic_is_not_a_refused_question(service, said, category):
    service(400, {"type": "error", "error": {"type": "invalid_request_error", "message": said}})
    with pytest.raises((httpx.HTTPStatusError, model_routes.ServiceError)) as e:
        model_routes.anthropic("p", model="m-0")
    why = model_routes.failure(e.value, "anthropic")
    assert why and (why.category, why.status) == (category, 400)


def test_a_call_gets_what_the_run_has_left_when_it_goes_out_not_when_it_began_to_wait(service, monkeypatch):
    got, left = service(200, {"content": [{"type": "text", "text": "{}"}]}), [9.0]
    with model_routes.holding(lambda: left.insert(0, 2.0)):  # it was held; meanwhile the run's time went by
        model_routes.anthropic("p", model="m-0", timeout=lambda: left[0])
    assert got["timeout"] == 2.0


def test_an_exam_stops_when_the_account_at_anthropic_is_empty(service, monkeypatch):
    monkeypatch.setenv("LA_MODEL", "claude-test")
    monkeypatch.setattr(model, "STRICT", True)
    service(400, {"error": {"message": "Your credit balance is too low to access the Anthropic API."}})
    with model.going_on({}), pytest.raises(model.ModelUnavailable, match="OUT_OF_QUOTA"):
        model.read_ack("USD 5.00 each", 10, 1)


def test_no_more_than_three_calls_go_to_anthropic_at_once(service, monkeypatch):
    now, most, lock = 0, 0, threading.Lock()

    def post(url, **_):
        nonlocal now, most
        with lock:
            now += 1
            most = max(most, now)
        time.sleep(0.05)
        with lock:
            now -= 1
        return httpx.Response(200, json=BODIES["anthropic"], request=httpx.Request("POST", url))

    service(200, {})
    monkeypatch.setattr(httpx, "post", post)
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda _: model_routes.anthropic("p", model="m-0"), range(8)))
    assert most == 3


def test_a_call_that_waited_for_its_place_does_not_start_after_stop(service, monkeypatch):
    """Four calls want three places. Stop is pressed while the fourth waits: it goes out only after Resume."""
    sent, stop, resume = [], threading.Event(), threading.Event()
    first, go_on = threading.Barrier(4), threading.Event()

    def post(url, **_):
        sent.append(stop.is_set())
        if len(sent) <= 3:
            first.wait(5)
            go_on.wait(5)
        return httpx.Response(200, json=BODIES["anthropic"], request=httpx.Request("POST", url))

    def hold():
        if stop.is_set():
            resume.wait(5)
            stop.clear()

    def call(_):
        with model_routes.holding(hold):
            return model_routes.anthropic("p", model="m-0")

    service(200, {})
    monkeypatch.setattr(httpx, "post", post)
    with ThreadPoolExecutor(4) as pool:
        calls = [pool.submit(call, k) for k in range(4)]
        first.wait(5)
        stop.set()
        go_on.set()
        until = time.monotonic() + 5
        while sum(c.done() for c in calls) < 3 and time.monotonic() < until:
            time.sleep(0.01)
        time.sleep(0.1)
        assert len(sent) == 3
        resume.set()
        for c in calls:
            c.result(5)
    assert sent == [False] * 4


def test_a_second_try_does_not_start_after_stop(ask, monkeypatch):
    """Stop pressed during the wait before the second try: the call looks at it again."""
    looks = []
    ask(status(503), {"unit_price": 5.0, "work": None})
    with model_routes.holding(lambda: looks.append(len(ask.asked))):
        model.read_ack("USD 5.00 each", 10, 1)
    assert looks == [0, 1]


def test_a_run_looks_at_stop_before_every_request_and_the_other_ways_do_not(ask, monkeypatch):
    held = []
    monkeypatch.setattr(activities_base, "ctxinfo", lambda inp: ("r", "i"))
    monkeypatch.setattr(trace, "emit", lambda *a, **k: {"hash": "0" * 64, **k})
    monkeypatch.setattr(budget, "before_model", lambda *a: None)
    monkeypatch.setattr(safety, "wait_while_stopped", lambda *a: held.append(a))
    for guard in (True, False):
        ask(status(503), {"unit_price": 5.0, "work": None})
        activities_base.ask_model({"guard": guard}, "read_ack", lambda: model.read_ack("USD 5.00 each", 10, 1))
    assert held == [("r", "i", "read_ack")] * 2


# --- the record of a task and its requests -------------------------------------------------------


@pytest.fixture
def records(monkeypatch):
    kept = []

    def emit(run, inst, kind, name, **facts):
        kept.append({"kind": kind, "name": name, "hash": f"{len(kept):064x}", **facts})
        return kept[-1]

    monkeypatch.setattr(activities_base, "ctxinfo", lambda inp: ("r", "i"))
    monkeypatch.setattr(trace, "emit", emit)
    return kept


def test_each_request_has_its_own_record_under_the_task(ask, records):
    ask(status(503, "token=abcdefgh12345"), "not json, mail me at a.person@example.com", {"unit_price": 5.0})
    model.RETRIES, before = 2, model.RETRIES
    try:
        activities_base.ask_model({}, "read_ack", lambda: model.read_ack("USD 5.00 each", 10, 1), line=1)
    finally:
        model.RETRIES = before
    task, *requests = records
    assert task["kind"] == "model" and task["prompt_version"] == prompts.PROMPT_VERSION
    assert task["prompt_hash"] == prompts.prompt_hash("read_ack") and len(task["prompt_sha256"]) == 64
    assert "requests" not in task and "example.com" not in json.dumps(task)
    assert [r["kind"] for r in requests] == ["model_request"] * 3
    assert {r["task"] for r in requests} == {task["hash"][:16]}
    assert [(r["status"], r.get("http_status"), r.get("refused")) for r in requests] == [
        ("error:HTTPStatusError", 503, None),
        ("ok", None, "not_json"),
        ("ok", None, None),
    ]
    assert task["input_tokens"] == 20 and all(r["ended"] >= r["started"] for r in requests)


def test_a_service_that_sends_no_count_is_counted(ask):
    ask(('{"unit_price": 5.0}', None, None))
    usage = model.read_ack("USD 5.00 each", 10, 1)[1]
    assert usage["input_tokens"] is None and usage["calls_without_usage"] == 1


def test_a_reason_for_the_other_supplier_is_replaced(ask, records):
    ask(said((1, "alt", "the dearer one"), (2, "dk", "fine"), (3, "dk", "fine")))
    out = activities_approve.match_batch(None, {"run": "r", "instance": "i", "batch": 0, "lines": LINES})
    assert out["reasons"][1].startswith("Authorized stock") and out["reasons"][2] == "fine"
    assert records[0]["overruled"] == [1]


def test_the_day_limit_presses_stop_before_the_next_call(monkeypatch, tmp_path):
    monkeypatch.setattr(budget.config, "RUNS", tmp_path)
    monkeypatch.setattr(budget, "MAX_TOKENS_PER_DAY", 100)
    monkeypatch.setattr(safety, "before_model", lambda *a: None)
    monkeypatch.setattr(safety, "wait_while_stopped", lambda *a: None)
    trips = []
    monkeypatch.setattr(safety, "trip", lambda run, inst, name, why, **k: trips.append((name, why)))
    budget.add(60)
    budget.add(0)
    budget.before_model("r", "i", "match_lines")
    assert not trips and budget.used_today() == 60
    budget.add(40)
    budget.before_model("r2", "i", "match_lines")
    assert trips[0][0] == "daily_tokens" and "100" in trips[0][1]


def test_a_secret_is_masked():
    text = "Authorization: Bearer abcdefghijkl, api_key=qwertyuiop, write to a.b@example.com"
    out = redact(text)
    assert "abcdefghijkl" not in out and "qwertyuiop" not in out and "@example" not in out


# --- the agent's one tool --------------------------------------------------------------------------


def test_the_search_tool_never_stops_the_task(monkeypatch):
    from lookagain import memory

    tool = crew.tools()[0].__class__(po="PO-1")

    class Memory:
        found = [{"line": 7}]

        def search(self, po, words, k):
            if self.found is None:
                raise httpx.ReadTimeout("slow")
            return self.found

    monkeypatch.setattr(memory, "Memory", Memory)
    assert json.loads(tool._run("brake")) == [{"line": 7}]
    Memory.found = []
    assert json.loads(tool._run("brake")) == []
    Memory.found = None
    assert json.loads(tool._run("brake")) == {"error": "the memory cannot be read now"}


@pytest.mark.parametrize(
    ("note", "price"),
    [
        ("we confirm 4 and a half dollars apiece", 4.5),
        ("price stays 12 bucks and a quarter", 12.25),
        ("a dollar and three quarters per bracket", 1.75),
        ("one and a quarter each, as agreed", 1.25),
        ("nine and three-quarters dollars per set", 9.75),
        ("unit USD 3 1/4", 3.25),
        ("unit USD 3½", 3.5),
        ("Unit price 1G.25 USD", 16.25),
        ("UNIT 0.G5", 0.65),
    ],
)
def test_a_price_with_a_part_or_a_scanned_g_is_read(note, price):
    assert any(abs(price - n) < 1e-9 for n in text_numbers.written_numbers(note))


def test_a_price_per_dozen_written_short_can_be_divided():
    for note in ("clips USD 4.80/doz", "clips USD 4.80 per dz"):
        assert model_checks.price_check(note, 600)({"unit_price": 0.4, "work": "4.80 / 12"}) is None


def test_words_that_only_look_like_a_part_add_nothing():
    said = text_numbers.written_numbers
    assert 71.0 not in said("at 7½ each")
    assert 6.0 not in said("GRADE G, PLUG TYPE G")
    assert said("price 25.00, quarter-turn valve") == {25.0}


ODD = [None, True, False, 0, -1, 1, 1.5, float("nan"), float("inf"), 10**400, "", "dk", "\ud800", [], ["dk"], [[]]]
ODD += [{}, {"id": "a"}, {"line": 1}, [None], [{"id": ["a"]}, {"id": None}]]


@pytest.mark.parametrize("dist", [["dk"], {"dist": "dk"}, None, 7])
def test_a_supplier_that_is_no_text_is_refused_not_a_crash(ask, dist):
    good = said((1, "dk", "a"), (2, "dk", "b"), (3, "dk", "c"))
    ask(said((1, dist, "a"), (2, "dk", "b"), (3, "dk", "c")), good)
    answer, usage = model.match_lines(LINES)
    assert reasons(answer)[1] == "a" and [r["why"] for r in usage["rejected"]] == ["wrong_shape"]


def test_no_json_makes_a_check_fall_over():
    """Every field of every answer, replaced by odd values: a check says yes or why not."""
    shapes = [
        ("match", {"lines": [{"line": 1, "dist": "dk", "why": "good"}]}),
        ("card", {"title": "Line 1", "options": [{"id": "a", "text": "t"}], "note": "n"}),
        ("price", {"unit_price": 5.0, "work": "5"}),
    ]
    checks = {
        "match": lambda: model_checks.MatchAnswer(LINES, 3, lambda some: "p").check,
        "card": lambda: model_checks.card_check([{"id": "a", "text": "t"}], [1.0]),
        "price": lambda: model_checks.price_check("USD 5.00 each", 1),
    }
    tried = 0
    for name, good in shapes:
        for bad in [*ODD, *_with_each_part_replaced(good)]:
            got = checks[name]()(bad) if isinstance(bad, dict) else None
            assert got is None or isinstance(got, model_checks.Refusal), (name, bad)
            tried += 1
    assert tried > 200


def _with_each_part_replaced(value):
    if isinstance(value, dict):
        for k in value:
            yield {x: v for x, v in value.items() if x != k}
            for new in [*ODD, *_with_each_part_replaced(value[k])]:
                yield {**value, k: new}
    elif isinstance(value, list):
        for new in [*ODD, *_with_each_part_replaced(value[0])]:
            yield [new, *value[1:]]


@pytest.mark.parametrize("price", ["NaN", "Infinity", "1" + "0" * 400, "true", "[5]"])
def test_a_price_that_is_no_real_number_is_refused(ask, price):
    ask(model.Reply(f'{{"unit_price": {price}}}', 1, 1), {"unit_price": 5.0})
    answer, usage = model.read_ack("USD 5.00 each", 10, 1)
    assert answer["unit_price"] == 5.0 and usage["rejected"]


def test_an_answer_nested_without_end_is_not_json(ask):
    ask(model.Reply('{"a":' * 200_000 + "}", 1, 1), {"unit_price": 5.0})
    _, usage = model.read_ack("USD 5.00 each", 10, 1)
    assert [r["why"] for r in usage["rejected"]] == ["not_json"]


def test_one_job_with_a_model_makes_the_run_a_real_one(monkeypatch):
    for name in settings.MODEL_SETTINGS:
        monkeypatch.delenv(name, raising=False)
    assert not model.real() and set(model.models().values()) == {model.STAND_IN}
    monkeypatch.setenv("LA_MODEL_READ_ACK", "gemini-other")
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    assert model.real() and machine.model_in_use()["model_per_job"]["read_ack"] == "gemini-other"
    assert machine.model_in_use()["model"] == model.STAND_IN


def test_a_stand_in_run_has_no_model_for_any_job_and_no_key(monkeypatch):
    for name in settings.MODEL_SETTINGS:
        monkeypatch.setenv(name, "gemini-x")
    settings.without_a_model()
    assert not model.real() and not set(settings.MODEL_SETTINGS) & settings.for_child().keys()


def test_every_setting_that_names_or_pays_a_model_is_in_the_list():
    assert set(model._JOB_SETTING.values()) == set(settings.MODEL_JOBS)
    named = {n for n in settings.SETTINGS if n.startswith("LA_MODEL") and n != "LA_MODEL_RETRIES"}
    keys = {
        n
        for n in settings.SETTINGS
        if n.endswith(("_KEY", "_KEY_B64")) and n.startswith(("GEMINI", "FAL", "ANTHROPIC"))
    }
    assert named | keys <= set(settings.MODEL_SETTINGS)


# --- the numbers a manager decides on ----------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "now", "note"),
    [
        ("Line 4: stock 20 of 600", {"stock": 20, "lead_weeks": 4}, "Lead time 4 weeks."),  # line 4 is no lead time
        ("Line 4: 20 of 600, rest in 4 weeks", {"stock": 20, "lead_weeks": 4}, ""),
        ("Line 4: a 4-week wait", {"stock": 20, "lead_weeks": 4}, "600 needed, 20 in stock."),
        ("Line 4: 20 of 600", {"stock": 20, "lead_weeks": 0}, ""),
        ("Line 4: dearer", {"unit_price": 5.0}, "Approved at USD 4.0, now USD 5.0."),
        ("Line 4: USD 4.00 to USD 5", {"unit_price": 5.0}, ""),
        ("Line 4: pack changed", {"moq": 1000}, "Minimum order 1000, 600 needed."),
        ("Line 4: pack changed", {}, ""),
        ("Line 4: 20 of 600", {"stock": 20, "lead_weeks": 1}, "Lead time 1 week."),
        ("Line 4: 20 of 600 pcs", {"stock": 20, "lead_weeks": 1.5}, "Lead time 1.5 weeks."),
        (
            "Line 4: short",
            {"stock": 20, "moq": 1000},
            "600 needed, 20 in stock. Lead time 2 weeks. Minimum order 1000.",
        ),
        (  # the rest may never arrive, so the lead time is the supplier's word
            "Line 4: status discontinued, 20 of 600",
            {"stock": 20, "life": {"value": "discontinued", "last_order": None}},
            "The supplier gives a lead time of 2 weeks.",
        ),
    ],
)
def test_code_adds_a_number_the_model_left_off_a_card(ask, title, now, note):
    offer = {"dist": "dk", "unit_price": 4.0, "stock": 900, "lead_weeks": 2, "packaging": "Bag", "moq": 1, **now}
    receipt = {"dist": "dk", "unit_price": 4.0, "qty": 600, "ppv": 0.05}
    ask({"title": title, "note": "", "options": [{"id": "skip", "text": "x"}]})
    got, usage = model.ask_card({"line": 4, "mpn": "M4", "qty": 600}, receipt, offer, [{"id": "skip", "text": "No"}])
    assert got["note"] == note and usage["fallback"] is False


# --- a number the note has only as a word -----------------------------------------------------


def quote(words, number):
    return {"words": words, "number": number}


@pytest.mark.parametrize(
    ("note", "answer", "right"),
    [
        (
            "Potvrzeno 21,60 USD za tucet",
            {"unit_price": 1.8, "work": "21.60 / 12", "quotes": [quote("tucet", 12)]},
            True,
        ),
        ("Potvrzeno 21,60 USD za tucet", {"unit_price": 1.8, "work": "21.60 / 12", "quotes": []}, False),
        ("Potvrzeno 21,60 USD za tucet", {"unit_price": 1.8, "work": "21.60 / 12"}, False),
        (
            "Potvrzeno 21,60 USD za tucet",
            {"unit_price": 1.8, "work": "21.60 / 12", "quotes": [quote("kopa", 12)]},
            False,
        ),
        (
            "Potvrzeno 21,60 USD za tucet",
            {"unit_price": 1.8, "work": "21.60 / 12", "quotes": [quote("tuce", 12)]},
            False,
        ),
        (
            "Potvrzeno 21,60 USD za tucet",
            {"unit_price": 2.0, "work": "21.60 / 12", "quotes": [quote("tucet", 12)]},
            False,
        ),
        ("Potvrzeno 21,60 USD za tucet", {"unit_price": 1.8, "work": None, "quotes": [quote("tucet", 12)]}, False),
        (
            "\ud55c \uc30d\uc5d0 3\ub2ec\ub7ec\ub85c \ud655\uc815",
            {"unit_price": 1.5, "work": "3 / 2", "quotes": [quote("\ud55c \uc30d", 2)]},
            True,
        ),
        ("Sieben Dollar das Stück", {"unit_price": 7, "work": "7", "quotes": [quote("Sieben Dollar", 7)]}, True),
        # a word code does know must mean what it means, and digits are no word
        ("USD 24.00 the dozen", {"unit_price": 2.4, "work": "24 / 10", "quotes": [quote("dozen", 10)]}, False),
        ("USD 24.00, box of 12", {"unit_price": 4.8, "work": "24 / 5", "quotes": [quote("box of 12", 5)]}, False),
        ("USD 24.00, ref 12", {"unit_price": 4.8, "work": "24 / 5", "quotes": [quote("12", 5)]}, False),
        # what is no quote at all
        ("USD 24.00 za tucet", {"unit_price": 2.0, "work": "24 / 12", "quotes": "tucet"}, False),
        ("USD 24.00 za tucet", {"unit_price": 2.0, "work": "24 / 12", "quotes": [["tucet", 12]]}, False),
        ("USD 24.00 za tucet", {"unit_price": 2.0, "work": "24 / 12", "quotes": [quote("tucet", True)]}, False),
        ("USD 24.00 za tucet", {"unit_price": 2.0, "work": "24 / 12", "quotes": [quote("tucet", "12")]}, False),
        (
            "USD 24.00 " + "za tucet " * 9,
            {"unit_price": 2.0, "work": "24 / 12", "quotes": [quote("za tucet " * 9, 12)]},
            False,
        ),
    ],
)
def test_a_number_written_as_a_word_counts_only_with_its_quote(note, answer, right):
    assert (model_checks.price_check(note, 600)(answer) is None) is right
