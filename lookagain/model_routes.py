"""The ways a prompt reaches a real model, each returning the same Reply, and what a failed
call means.

  gemini     Google's Gemini API (GEMINI_API_KEY); asked for JSON in the job's schema
  fal        the same model through fal.ai's OpenRouter endpoint (FAL_KEY); it has no JSON switch
  nasiko     Nasiko's LLM router, OpenAI format (routing token); it ends at the fal converter
  anthropic  Anthropic's Messages API (ANTHROPIC_API_KEY)
  claude-cli the `claude` program signed in on this computer, paid by its subscription (claude_program.py)

Every route has the same limit on the answer's length and the same time limit. A token count the
service did not send is None, never 0.
"""

from __future__ import annotations

import base64
import json
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Literal, NamedTuple

import httpx

from . import config, settings
from .prompts import SYSTEM
from .redact import redact

MAX_ANSWER_TOKENS = 8000  # thinking included
CALL_TIMEOUT_S = 120.0
LONGEST_WAIT_S = 120.0  # at most this long, even when the service asks for more
ROUTER_EXTRA_S = 60.0  # Nasiko's router waits for the service behind it, so it gets this much longer

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
FAL_URL = "https://fal.run/openrouter/router"
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_AT_ONCE = threading.BoundedSemaphore(3)  # calls side by side in one process; the key may serve other work too
# An empty account and a spending limit that is reached come as HTTP 400, the status of a bad question.
NO_CREDIT = ("credit balance is too low", "specified api usage limits", "specified workspace api usage limits")
DISABLED = "organization has been disabled"  # HTTP 400 as well

# Called when a call is about to go out: it waits there while Stop is on. A run sets it (activities_base); an exam
# has none. A call may wait long for its place, and Stop may have been pressed meanwhile.
HOLD: ContextVar[Callable[[], object] | None] = ContextVar("hold", default=None)


@contextmanager
def holding(hold: Callable[[], object] | None) -> Iterator[None]:
    token = HOLD.set(hold)
    try:
        yield
    finally:
        HOLD.reset(token)


@contextmanager
def place(free: threading.BoundedSemaphore) -> Iterator[None]:
    """One of the places for calls side by side, and a last look at Stop once it is ours."""
    with free:
        if hold := HOLD.get():
            hold()
        yield


Category = Literal["key", "quota", "rate", "outage", "timeout", "refused"]
RETRY: set[Category] = {"rate", "outage", "timeout"}  # asking again may help; for the others it cannot


class Reply(NamedTuple):
    """One answer. A test's stand-in may give only the first three."""

    text: str
    input_tokens: int | None = None
    output_tokens: int | None = None  # thinking included
    cached_tokens: int | None = None  # the part of input_tokens the service had cached
    thinking_tokens: int | None = None  # the part of output_tokens spent thinking
    model: str | None = None  # the model that answered, as the service names it
    finish: str | None = None  # "length" when the answer was cut off at the limit


class ServiceError(RuntimeError):
    """The service answered, but not with an answer: its own error in a 200, or a body that is not JSON.
    `category`: what went wrong, when the service says it in its own way and not with an HTTP status."""

    def __init__(self, text: str, status: int | None = None, category: Category | None = None) -> None:
        super().__init__(redact(text))
        self.status = status
        self.category: Category | None = category


def _count(v: object, least: int = 0) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= least else None


def _dict(v: object) -> dict:
    return v if isinstance(v, dict) else {}


def _post(url: str, headers: dict[str, str], body: dict, timeout: float) -> dict:
    r = httpx.post(url, headers=headers, timeout=timeout, json=body)
    r.raise_for_status()
    try:
        d = r.json()
    except ValueError:
        raise ServiceError("the answer is not JSON") from None
    if not isinstance(d, dict):
        raise ServiceError("the answer is not a JSON object")
    if d.get("error"):
        code = _dict(d["error"]).get("code")
        raise ServiceError(str(d["error"]), code if isinstance(code, int) else None)
    return d


# Seconds, or a way to ask for them: what a run has left counts from when the call goes out, not from when it began to
# wait for its place.
Limit = float | Callable[[], float] | None


def _limit(timeout: Limit, usual: float = CALL_TIMEOUT_S) -> float:
    left = timeout() if callable(timeout) else timeout
    return usual if left is None else min(usual, left)


def gemini(prompt: str, *, model: str | None = None, schema: dict | None = None, timeout: Limit = None) -> Reply:
    shape = {"responseSchema": schema} if schema else {}
    d = _post(
        GEMINI_URL.format(model=model or settings.text("LA_MODEL")),
        {"x-goog-api-key": settings.text("GEMINI_API_KEY")},
        {
            "systemInstruction": {"parts": [{"text": SYSTEM}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "maxOutputTokens": MAX_ANSWER_TOKENS,
                **shape,
            },
        },
        _limit(timeout),
    )
    first = _dict((d.get("candidates") or [{}])[0])
    parts = _dict(first.get("content")).get("parts") or []
    finish = first.get("finishReason")
    if not first and _dict(d.get("promptFeedback")).get("blockReason"):  # the question itself was turned down
        finish = "content_filter"
    u = _dict(d.get("usageMetadata"))
    said, thought = _count(u.get("candidatesTokenCount")), _count(u.get("thoughtsTokenCount"))
    return Reply(
        text="".join(p.get("text", "") for p in parts if not p.get("thought")),
        input_tokens=_count(u.get("promptTokenCount"), 1),
        output_tokens=_count((said or 0) + (thought or 0), 1),
        cached_tokens=_count(u.get("cachedContentTokenCount")),
        thinking_tokens=thought,
        model=d.get("modelVersion"),
        finish="length" if finish == "MAX_TOKENS" else finish,
    )


def _openai_usage(d: dict) -> dict[str, int | None]:
    """The usage block OpenRouter and OpenAI-style routers send."""
    u = _dict(d.get("usage"))
    return {
        "input_tokens": _count(u.get("prompt_tokens"), 1),
        "output_tokens": _count(u.get("completion_tokens"), 1),
        "cached_tokens": _count(_dict(u.get("prompt_tokens_details")).get("cached_tokens")),
        "thinking_tokens": _count(_dict(u.get("completion_tokens_details")).get("reasoning_tokens")),
    }


def _cut(finish: object, output: int | None, limit: int) -> str | None:
    """A service that does not say why it stopped, but spent the whole limit, was cut off."""
    if finish in ("length", "max_tokens") or (finish is None and output is not None and output >= limit):
        return "length"
    return finish if isinstance(finish, str) else None


def fal_key() -> str | None:
    if settings.find("FAL_KEY"):
        return settings.text("FAL_KEY")
    if settings.find("FAL_KEY_B64"):  # the key stored base64-encoded
        return base64.b64decode(settings.text("FAL_KEY_B64")).decode().strip()
    return None


def fal_reply(
    system: str, prompt: str, model: str, max_tokens: int = MAX_ANSWER_TOKENS, timeout: Limit = None
) -> Reply:
    """One call to fal.ai's OpenRouter endpoint (also used by fal_openai.py, the converter Nasiko's
    LLM router calls). This endpoint requires reasoning on."""
    d = _post(
        FAL_URL,
        {"Authorization": f"Key {fal_key()}"},
        {
            "model": "google/" + model,
            "system_prompt": system,
            "prompt": prompt,
            "reasoning": True,
            "max_tokens": max_tokens,
        },
        _limit(timeout),
    )
    use = _openai_usage(d)
    return Reply(
        text=d.get("output") or "",
        **use,
        model=d.get("model"),
        finish=_cut(d.get("finish_reason"), use["output_tokens"], max_tokens),
    )


def fal(prompt: str, *, model: str | None = None, schema: dict | None = None, timeout: Limit = None) -> Reply:
    return fal_reply(SYSTEM, prompt, model or settings.text("LA_MODEL"), timeout=timeout)


def nasiko_token() -> str | None:
    if settings.find("NASIKO_LLM_TOKEN"):
        return settings.text("NASIKO_LLM_TOKEN")
    f = config.secret_file("nasiko-llm.json")  # written by `python -m lookagain.nasiko setup --apply`
    if not f.exists():
        return None
    try:
        return json.loads(f.read_text()).get("token")
    except ValueError:
        return None


def nasiko(
    prompt: str,
    *,
    model: str | None = None,
    schema: dict | None = None,
    timeout: Limit = None,
    traceparent: str | None = None,
) -> Reply:
    """The router answers with the model the agent's config names and records the call itself."""
    headers = {"Authorization": f"Bearer {nasiko_token()}"}
    if traceparent:
        headers["traceparent"] = traceparent
    d = _post(
        settings.text("NASIKO_URL").rstrip("/") + "/v1/chat/completions",
        headers,
        {
            "model": model or settings.text("LA_MODEL"),
            "max_tokens": MAX_ANSWER_TOKENS,
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
        },
        _limit(timeout, CALL_TIMEOUT_S + ROUTER_EXTRA_S),
    )
    first = _dict((d.get("choices") or [{}])[0])
    use = _openai_usage(d)
    return Reply(
        text=_dict(first.get("message")).get("content") or "",
        **use,
        model=d.get("model"),
        finish=_cut(first.get("finish_reason"), use["output_tokens"], MAX_ANSWER_TOKENS),
    )


def anthropic(prompt: str, *, model: str | None = None, schema: dict | None = None, timeout: Limit = None) -> Reply:
    try:
        with place(ANTHROPIC_AT_ONCE):
            d = _post(
                ANTHROPIC_URL,
                {"x-api-key": settings.text("ANTHROPIC_API_KEY"), "anthropic-version": "2023-06-01"},
                {
                    "model": model or settings.text("LA_MODEL"),
                    "max_tokens": MAX_ANSWER_TOKENS,
                    "system": SYSTEM,
                    "messages": [{"role": "user", "content": prompt}],
                },
                _limit(timeout),
            )
    except httpx.HTTPStatusError as e:
        said = e.response.text.lower()
        if DISABLED in said:
            raise ServiceError("the account is disabled", e.response.status_code, "quota") from None
        if any(words in said for words in NO_CREDIT):
            raise ServiceError("the account has no credit left", e.response.status_code, "quota") from None
        raise
    u = _dict(d.get("usage"))
    fresh, cached = _count(u.get("input_tokens")), _count(u.get("cache_read_input_tokens"))
    written = _count(u.get("cache_creation_input_tokens"))
    return Reply(
        text="".join(b.get("text", "") for b in d.get("content") or [] if b.get("type") == "text"),
        input_tokens=None if fresh is None else _count(fresh + (cached or 0) + (written or 0), 1),
        output_tokens=_count(u.get("output_tokens"), 1),
        cached_tokens=cached,
        thinking_tokens=_count(_dict(u.get("output_tokens_details")).get("thinking_tokens")),
        model=d.get("model"),
        finish=_cut(d.get("stop_reason"), None, MAX_ANSWER_TOKENS),
    )


KEYS = {
    "gemini": "GEMINI_API_KEY",
    "fal": "FAL_KEY",
    "nasiko": "NASIKO_LLM_TOKEN (or `python -m lookagain.nasiko setup --apply`)",
    "anthropic": "ANTHROPIC_API_KEY",
    "claude-cli": "the sign-in of the `claude` program (`claude auth login`; CLAUDE_BIN says where it is)",
}


# Why a service ended an answer it would not give, as each names it (Reply.finish).
WITHHELD = {"SAFETY", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "RECITATION", "content_filter", "refusal"}


class Failure(NamedTuple):
    """Why a call gave no answer, in words a person can act on. Never holds the service's own text."""

    category: Category
    status: int | None
    fix: str
    after_s: float | None = None  # how long the service asks us to wait


def failure(e: Exception, route: str) -> Failure | None:
    """What went wrong with a model call, or None when the error is not the service's (a bug: it is raised)."""
    if isinstance(e, httpx.TimeoutException):
        return Failure("timeout", None, "the service was too slow; it is asked again")
    if isinstance(e, httpx.HTTPStatusError):
        status: int | None = e.response.status_code
    elif isinstance(e, ServiceError):
        status = e.status
    elif isinstance(e, httpx.TransportError):
        return Failure("outage", None, "the service could not be reached")
    else:
        return None
    key = KEYS.get(route, "the key")
    category = (e.category if isinstance(e, ServiceError) else None) or _by_status(status)
    fix: dict[Category, str] = {
        "key": f"check {key}",
        "quota": "the subscription's limit is reached; go on when it starts again"
        if route == "claude-cli"
        else f"the account behind {key} has no credit left, reached its spending limit, or is disabled",
        "rate": "too many calls for this account; it is asked again after a wait",
        "timeout": "the service was too slow; it is asked again",
        "outage": "the service failed; it is asked again",
        "refused": f"the service refused the request; check LA_MODEL, LA_MODEL_VIA and {key}",
    }
    return Failure(category, status, fix[category], _asked_to_wait(e))


def _asked_to_wait(e: Exception) -> float | None:
    said = e.response.headers.get("retry-after", "") if isinstance(e, httpx.HTTPStatusError) else ""
    return min(float(said), LONGEST_WAIT_S) if said.isascii() and said.isdigit() else None


def _by_status(status: int | None) -> Category:
    named: dict[int, Category] = {401: "key", 403: "key", 402: "quota", 429: "rate", 408: "timeout", 504: "timeout"}
    if status is None or (status >= 500 and status not in named):
        return "outage"
    return named.get(status, "refused")
