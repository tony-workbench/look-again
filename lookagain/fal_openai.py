"""An OpenAI-compatible front for fal.ai's OpenRouter endpoint, so Nasiko's LLM router can use
it as a custom provider (custom providers must speak OpenAI's format with Bearer auth; fal
wants its own body and `Authorization: Key ...`).

  scripts/nasiko.sh converter          # starts it on 127.0.0.1:8790 (LA_FAL_OPENAI_PORT)

  GET  /v1/models            the one model it serves (LA_MODEL, default gemini-4-hydrogen)
  POST /v1/chat/completions  OpenAI chat body in; the same fal call model.py makes
                             (model_routes.fal_reply); OpenAI-shaped answer out, with usage

With a claude-* LA_MODEL it asks the `claude` program signed in on this computer instead (claude_program.py), and
needs no key.

  GET  /health               no secret needed, says nothing about the key

Every /v1 call must carry `Authorization: Bearer <secret>`, the random secret in
runs/secrets/fal-openai.secret (made on first start, readable by this user only). Nasiko keeps
the same secret, encrypted, as the custom provider's API key. The FAL key comes from the
environment (FAL_KEY or FAL_KEY_B64) and never leaves this process except to fal.run.
Each call spends money, so only the configured model is served, one call may ask for at most
LA_FAL_OPENAI_MAX_TOKENS answer tokens, and at most LA_FAL_OPENAI_PER_MINUTE calls go out in a minute.
The log has one line per call (status, tokens, time, trace id), never a prompt, a key or the secret.
"""

from __future__ import annotations

import functools
import hmac
import json
import os
import secrets
import time
import uuid
from collections.abc import Iterator

import anyio
import httpx
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse

from . import claude_program, config, model_routes, schemas, settings
from .log import error_code, log
from .schemas import ChatIn, ChatMessage
from .web_guard import Limits

PORT = settings.whole("LA_FAL_OPENAI_PORT")
SECRET_FILE = config.secret_file("fal-openai.secret")
MODEL = settings.find("LA_MODEL") or "gemini-4-hydrogen"
CLAUDE = MODEL.startswith("claude")
MAX_TOKENS = settings.whole("LA_FAL_OPENAI_MAX_TOKENS")
LIMITS = Limits({"call": settings.whole("LA_FAL_OPENAI_PER_MINUTE"), "wrong_secret": 20})


def secret() -> str:
    """The shared secret; made once, readable by this user only."""
    if not SECRET_FILE.exists():
        old = os.umask(0o077)
        try:
            SECRET_FILE.write_text(secrets.token_urlsafe(32) + "\n")
        finally:
            os.umask(old)
    return SECRET_FILE.read_text().strip()


class Refused(Exception):
    """An error in OpenAI's shape, which is what Nasiko's router reads."""

    def __init__(self, status: int, message: str, kind: str, code: str, retry_after: float = 0) -> None:
        super().__init__(message)
        self.status, self.message, self.kind, self.code, self.retry_after = status, message, kind, code, retry_after


def _error_body(message: str, kind: str, code: str) -> dict:
    return {"error": {"message": message, "type": kind, "code": code}}


def _text(content: str | list[dict[str, object]] | None) -> str:
    """OpenAI message content: a string, or a list of parts of which the text ones count."""
    if isinstance(content, list):
        return "".join(str(p.get("text") or "") for p in content if p.get("type") in ("text", "input_text"))
    return content or ""


def split_messages(messages: list[ChatMessage]) -> tuple[str, str]:
    """fal takes one system prompt and one prompt: system messages join the first, the rest the
    second (a single user message is passed as is; a longer chat keeps who said what)."""
    system = "\n\n".join(_text(m.content) for m in messages if m.role in ("system", "developer"))
    rest = [m for m in messages if m.role not in ("system", "developer")]
    if len(rest) == 1 and rest[0].role == "user":
        return system, _text(rest[0].content)
    return system, "\n\n".join(f"{m.role}: {_text(m.content)}" for m in rest)


def _owner() -> str:
    return "claude-cli" if CLAUDE else "fal-openrouter"


def served(name: str | None) -> bool:
    return not name or name.split("/")[-1] == MODEL


app = FastAPI(title="fal-openai", docs_url=None, redoc_url=None, openapi_url=None)
schemas.add_error_handlers(app, "converter")


@app.exception_handler(Refused)
async def refused(request: Request, exc: Refused) -> JSONResponse:
    log("converter_refused", "warning", route=request.url.path, status=exc.status, code=exc.code)
    headers = {"retry-after": str(round(exc.retry_after))} if exc.retry_after else None
    return JSONResponse(_error_body(exc.message, exc.kind, exc.code), status_code=exc.status, headers=headers)


@app.exception_handler(RequestValidationError)
async def bad_field(request: Request, exc: RequestValidationError) -> JSONResponse:
    body = _error_body(schemas.field_errors(exc), "invalid_request_error", "BAD_FIELD")
    return JSONResponse(body, status_code=422)


_SECRET: list[str] = []  # read once, at the first request: a file changed later does not change who may call


def authorized(request: Request) -> None:
    if not _SECRET:
        _SECRET.append(secret())
    key = _SECRET[0]
    got = request.headers.get("authorization", "")
    if len(key) >= 32 and got.startswith("Bearer ") and hmac.compare_digest(got[7:].strip().encode(), key.encode()):
        return
    wait = LIMITS.wait("wrong_secret", request.client.host if request.client else "")
    if wait:
        raise Refused(429, "too many wrong secrets; wait", "rate_limit_error", "TOO_MANY_REQUESTS", wait)
    raise Refused(401, "missing or wrong bearer secret", "authentication_error", "BEARER_SECRET")


@app.get("/health")
def health() -> dict:
    return {
        **schemas.health("converter").model_dump(),
        "model": MODEL,
        "fal_key": bool(model_routes.fal_key()),
        "model_from": _owner(),
    }


@app.get("/v1/models", dependencies=[Depends(authorized)])
def models() -> dict:
    return {"object": "list", "data": [{"id": MODEL, "object": "model", "created": 0, "owned_by": _owner()}]}


def _usage(r: model_routes.Reply) -> dict:
    """OpenAI's usage block. fal sends no count now and then; those are 0 here, as the format has no "unknown"."""
    tin, tout = r.input_tokens or 0, r.output_tokens or 0
    out: dict = {"prompt_tokens": tin, "completion_tokens": tout, "total_tokens": tin + tout}
    if r.cached_tokens is not None:
        out["prompt_tokens_details"] = {"cached_tokens": r.cached_tokens}
    if r.thinking_tokens is not None:
        out["completion_tokens_details"] = {"reasoning_tokens": r.thinking_tokens}
    return out


async def _ask(body: ChatIn) -> model_routes.Reply:
    """One call to fal, or to the claude program. Upstream errors keep their status, never their body
    (it could echo the request)."""
    system, prompt = split_messages(body.messages)
    cap = min(body.max_completion_tokens or body.max_tokens or MAX_TOKENS, MAX_TOKENS)
    call = claude_program.reply if CLAUDE else model_routes.fal_reply
    try:
        return await anyio.to_thread.run_sync(functools.partial(call, system, prompt, MODEL, cap))
    except httpx.TimeoutException as e:
        raise Refused(504, "the model did not answer in time", "upstream_error", "UPSTREAM_TIMEOUT") from e
    except httpx.HTTPStatusError as e:
        status = e.response.status_code
        if status == 402:  # passed on as it is, so the caller can tell "no money left" from a passing error
            raise Refused(402, "the fal account is out of credit", "upstream_error", "OUT_OF_QUOTA") from e
        raise Refused(502, f"fal answered {status}", "upstream_error", f"UPSTREAM_{status}") from e
    except (httpx.HTTPError, RuntimeError, ValueError) as e:
        why = model_routes.failure(e, "claude-cli") if CLAUDE else None
        if why and why.category == "quota":
            raise Refused(402, why.fix, "upstream_error", "OUT_OF_QUOTA") from e
        if why and why.category in ("key", "rate"):
            status, code = (503, "NOT_SIGNED_IN") if why.category == "key" else (429, "UPSTREAM_429")
            raise Refused(status, why.fix, "upstream_error", code) from e
        raise Refused(502, f"the model call failed: {type(e).__name__}", "upstream_error", "UPSTREAM_FAILED") from e


def _events(base: dict, text: str, finish: str, usage: dict) -> Iterator[str]:
    """The whole answer as one streamed piece, then the end and the usage."""
    delta = {"role": "assistant", "content": text}
    for more in (
        {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
        {"choices": [], "usage": usage},
    ):
        yield f"data: {json.dumps({**base, **more})}\n\n"
    yield "data: [DONE]\n\n"


@app.post("/v1/chat/completions", dependencies=[Depends(authorized)], response_model=None)
async def chat(body: ChatIn, request: Request) -> dict | Response:
    if not served(body.model):
        raise Refused(404, f"this endpoint serves only {MODEL}", "not_found_error", "OTHER_MODEL")
    if CLAUDE and not claude_program.find():
        raise Refused(503, "the claude program is not on this computer", "server_error", "NO_CLAUDE_PROGRAM")
    if not CLAUDE and not model_routes.fal_key():
        raise Refused(503, "no FAL key in the converter's environment", "server_error", "NO_FAL_KEY")
    if wait := LIMITS.wait("call", "all"):
        raise Refused(429, "too many calls in a minute", "rate_limit_error", "TOO_MANY_REQUESTS", wait)
    t = time.monotonic()
    trace_id = "".join((request.headers.get("traceparent") or "").split("-")[1:2]) or None
    try:
        reply = await _ask(body)
    except Refused as e:
        cause = error_code(e.__cause__) if e.__cause__ else None
        log(
            "fal_call_failed", "error", trace=trace_id, code=e.code, cause=cause, seconds=round(time.monotonic() - t, 1)
        )
        raise
    usage, finish = _usage(reply), "length" if reply.finish == "length" else "stop"
    log("fal_call", trace=trace_id, status=200, seconds=round(time.monotonic() - t, 1), tokens=usage)
    base = {"id": "chatcmpl-" + uuid.uuid4().hex[:24], "created": int(time.time()), "model": MODEL}
    if body.stream:
        chunk = {**base, "object": "chat.completion.chunk"}
        return StreamingResponse(_events(chunk, reply.text, finish, usage), media_type="text/event-stream")
    choice = {"index": 0, "message": {"role": "assistant", "content": reply.text}, "finish_reason": finish}
    return {**base, "object": "chat.completion", "choices": [choice], "usage": usage}


def main() -> None:
    import uvicorn

    secret()  # made before the first request, so setup can read it
    log("converter_started", port=PORT, model=MODEL)
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning", access_log=False)


if __name__ == "__main__":
    main()
