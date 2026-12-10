"""An OpenAI-compatible front for fal.ai's OpenRouter endpoint, so Nasiko's LLM router can use
it as a custom provider (custom providers must speak OpenAI's format with Bearer auth; fal
wants its own body and `Authorization: Key ...`).

  scripts/nasiko.sh converter          # starts it on 127.0.0.1:8790 (LA_FAL_OPENAI_PORT)

  GET  /v1/models            the one model it serves (LA_MODEL, default gemini-4-hydrogen)
  POST /v1/chat/completions  OpenAI chat body in; the same fal call model.py makes
                             (model.fal_chat); OpenAI-shaped answer out, with usage
  GET  /health               no secret needed, says nothing about the key

Every /v1 call must carry `Authorization: Bearer <secret>`, the random secret in
runs/fal-openai.secret (made on first start, mode 0600; runs/ is gitignored). Nasiko keeps
the same secret, encrypted, as the custom provider's API key. The FAL key comes from the
environment (FAL_KEY or FAL_KEY_B64) and never leaves this process except to fal.run.
Only the configured model is served, so the secret cannot be used to spend on another one.
Nothing here logs a prompt, a key or the secret.
"""
from __future__ import annotations

import hmac
import json
import os
import secrets
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from . import config, model

PORT = int(os.environ.get("LA_FAL_OPENAI_PORT", "8790"))
SECRET_FILE = config.RUNS / "fal-openai.secret"
MODEL = os.environ.get("LA_MODEL") or "gemini-4-hydrogen"


def secret() -> str:
    """The shared secret; made once, readable by this user only."""
    if not SECRET_FILE.exists():
        old = os.umask(0o077)
        try:
            SECRET_FILE.write_text(secrets.token_urlsafe(32) + "\n")
        finally:
            os.umask(old)
    return SECRET_FILE.read_text().strip()


def _err(status: int, message: str, kind: str = "invalid_request_error") -> JSONResponse:
    return JSONResponse({"error": {"message": message, "type": kind}}, status_code=status)


def _text(content) -> str:
    """OpenAI message content: a string, or a list of parts of which the text ones count."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") in ("text", "input_text"))
    return ""


def split_messages(messages: list[dict]) -> tuple[str, str]:
    """fal takes one system prompt and one prompt: system messages join the first, the rest the
    second (a single user message is passed as is; a longer chat keeps who said what)."""
    system = "\n\n".join(_text(m.get("content")) for m in messages if m.get("role") in ("system", "developer"))
    rest = [m for m in messages if m.get("role") not in ("system", "developer")]
    if len(rest) == 1 and rest[0].get("role") == "user":
        return system, _text(rest[0].get("content"))
    return system, "\n\n".join(f"{m.get('role', 'user')}: {_text(m.get('content'))}" for m in rest)


def served(name: str | None) -> bool:
    return not name or name.split("/")[-1] == MODEL


app = FastAPI(title="fal-openai", docs_url=None, redoc_url=None, openapi_url=None)


_SECRET: list = []   # read once, at the first request: a file changed later does not change who may call


def _authorized(request: Request) -> bool:
    if not _SECRET:
        _SECRET.append(secret())
    key = _SECRET[0]
    got = request.headers.get("authorization", "")
    return len(key) >= 32 and got.startswith("Bearer ") and hmac.compare_digest(got[7:].strip().encode(), key.encode())


@app.get("/health")
def health() -> dict:
    return {"ok": True, "model": MODEL, "fal_key": bool(model._fal_key())}


@app.get("/v1/models")
def models(request: Request):
    if not _authorized(request):
        return _err(401, "missing or wrong bearer secret", "authentication_error")
    return {"object": "list", "data": [{"id": MODEL, "object": "model", "created": 0, "owned_by": "fal-openrouter"}]}


@app.post("/v1/chat/completions")
async def chat(request: Request):
    if not _authorized(request):
        return _err(401, "missing or wrong bearer secret", "authentication_error")
    try:
        body = await request.json()
    except ValueError:
        return _err(400, "body is not JSON")
    if not isinstance(body, dict) or not isinstance(body.get("messages"), list) or not body["messages"]:
        return _err(400, "messages is required")
    if not served(body.get("model")):
        return _err(404, f"this endpoint serves only {MODEL}", "not_found_error")
    if not model._fal_key():
        return _err(503, "no FAL key in the converter's environment", "server_error")
    system, prompt = split_messages(body["messages"])
    cap = body.get("max_completion_tokens") or body.get("max_tokens") or 8000
    try:
        import anyio
        text, tin, tout = await anyio.to_thread.run_sync(lambda: model.fal_chat(system, prompt, MODEL, int(cap)))
    except Exception as e:   # the upstream's status, never its body (it could echo the request)
        status = getattr(getattr(e, "response", None), "status_code", None)
        return _err(502, f"fal call failed: {type(e).__name__}" + (f" {status}" if status else ""), "upstream_error")
    cid, now = "chatcmpl-" + uuid.uuid4().hex[:24], int(time.time())
    usage = {"prompt_tokens": tin or 0, "completion_tokens": tout or 0, "total_tokens": (tin or 0) + (tout or 0)}
    if body.get("stream"):
        def events():
            base = {"id": cid, "object": "chat.completion.chunk", "created": now, "model": MODEL}
            yield "data: " + json.dumps({**base, "choices": [{"index": 0, "delta": {"role": "assistant", "content": text},
                                                              "finish_reason": None}]}) + "\n\n"
            yield "data: " + json.dumps({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}) + "\n\n"
            yield "data: " + json.dumps({**base, "choices": [], "usage": usage}) + "\n\n"
            yield "data: [DONE]\n\n"
        return StreamingResponse(events(), media_type="text/event-stream")
    return {"id": cid, "object": "chat.completion", "created": now, "model": MODEL,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
            "usage": usage}


def main() -> None:
    import uvicorn
    secret()   # made before the first request, so setup can read it
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning", access_log=False)


if __name__ == "__main__":
    main()
