"""Model calls through the `claude` program that is signed in on this computer (LA_MODEL_VIA=claude-cli): they are
paid by the Claude subscription, and no API key is used.

Each call starts the program once, in print mode, and reads the events it writes. It gets:
  - the prompt on standard input and the system prompt in a file, so neither can be read in the process list
  - no tools, no MCP servers, no settings, instructions, plugins or hooks of the person or a project
  - an empty working folder, and no saved session
  - a short list of environment variables (PASSED_ON), so no key of this process reaches it
The program still adds a few lines of its own to the system prompt: the date, the system, its working folder and the
email address of the account.

An answer is used only when the program says that it used no API key and had no tools. The program does not
try again by itself: model.py decides that, as for every service. When the subscription's limit is reached, or the
share of it that LA_CLAUDE_STOP_AT allows, the call fails as `quota`: an exam stops and goes on later from there, and a
run holds until Resume (activities_base.ask_model).
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import httpx

from . import settings
from .log import log
from .model_routes import MAX_ANSWER_TOKENS, Category, Limit, Reply, ServiceError, _count, _dict, _limit, place
from .prompts import SYSTEM

AT_ONCE = threading.BoundedSemaphore(3)  # calls side by side, so the person's own work with Claude has room
EFFORT = "medium"  # how much the model thinks; fixed, so two exams are asked the same way
PASSED_ON = ("HOME", "USER", "LOGNAME", "PATH", "SHELL", "LANG", "LC_ALL", "TMPDIR", "CLAUDE_CONFIG_DIR")
PROXIES = ("HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy")
# A prompt holds a supplier's words. The program would read "@" and a path in them as a wish to attach that file, and
# some words as a wish to think longer: both are off. So is its switch to another model after a refusal.
SWITCHES = {
    "CLAUDE_CODE_DISABLE_ATTACHMENTS": "1",
    "CLAUDE_CODE_DISABLE_ULTRATHINK": "1",
    "CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK": "1",
    "CLAUDE_CODE_MAX_RETRIES": "0",
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    "DISABLE_AUTOUPDATER": "1",
}
FLAGS = (
    *("--print", "--input-format", "text", "--output-format", "stream-json", "--verbose"),
    *("--tools", "", "--strict-mcp-config", "--safe-mode", "--setting-sources", "", "--disable-slash-commands"),
    *("--no-session-persistence", "--max-turns", "1", "--effort", EFFORT),
)

# What the program calls an error, in the words every service's errors are told apart with.
CATEGORIES: dict[str, Category] = {
    **dict.fromkeys(("authentication_failed", "oauth_org_not_allowed", "account_on_hold"), "key"),
    **dict.fromkeys(("verification_required", "cloud_credential_error"), "key"),
    **dict.fromkeys(("usage_limit_reached", "model_requires_usage_credits", "billing_error"), "quota"),
    "long_context_credits_required": "quota",
    "rate_limit": "rate",
    **dict.fromkeys(("overloaded", "server_error"), "outage"),
    **dict.fromkeys(("invalid_request", "model_not_found"), "refused"),
}
LIMIT_WORDS = ("You've hit your", "You've reached your", "You're out of", "Claude AI usage limit reached")
SIGN_IN_WORDS = ("Not logged in", "Please run /login", "Authentication required", "Invalid API key")

# The share of the subscription's limit the last answer reported, and when that limit starts again (epoch seconds).
_used: dict[str, float] = {}


def find() -> str | None:
    """Where the program is, or None: CLAUDE_BIN, else `claude` on the PATH."""
    return shutil.which(settings.find("CLAUDE_BIN") or "claude")


def version() -> dict[str, str | None]:
    """For a results file: which version of the program is asked, and how much the model is told to think."""
    try:
        argv = [find() or "claude", "--version"]
        env = settings.only((*PASSED_ON, *PROXIES), **SWITCHES)
        said = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=20, check=True).stdout.split()
    except (OSError, subprocess.SubprocessError):
        said = []
    return {"version": said[0] if said else None, "effort": EFFORT}


def reply(system: str, prompt: str, model: str, max_tokens: int = MAX_ANSWER_TOKENS, timeout: Limit = None) -> Reply:
    """One question to the program. Raises what model_routes.failure() can tell apart."""
    program = find()
    if not program:
        raise ServiceError("the claude program is not on this computer", category="key")
    with tempfile.TemporaryDirectory(prefix="look-again-") as folder:
        work, words = Path(folder) / "empty", Path(folder) / "system.txt"
        work.mkdir()
        words.write_text(system)
        command = [program, *FLAGS, "--model", model, "--system-prompt-file", str(words)]
        env = settings.only((*PASSED_ON, *PROXIES), CLAUDE_CODE_MAX_OUTPUT_TOKENS=str(max_tokens), **SWITCHES)
        with place(AT_ONCE):
            _room_left()
            out, code = _run(command, prompt, env, work, _limit(timeout))
    return _read(_events(out), code)


def claude_cli(prompt: str, *, model: str | None = None, schema: dict | None = None, timeout: Limit = None) -> Reply:
    return reply(SYSTEM, prompt, model or settings.text("LA_MODEL"), timeout=timeout)


def _run(command: list[str], prompt: str, env: dict[str, str], cwd: Path, limit: float) -> tuple[str, int]:
    pipe = subprocess.PIPE
    try:  # its own process group, so nothing it started outlives the call
        p = subprocess.Popen(
            command, stdin=pipe, stdout=pipe, stderr=subprocess.DEVNULL, env=env, cwd=cwd, start_new_session=True
        )
    except OSError as e:
        raise ServiceError(f"the claude program did not start: {type(e).__name__}", category="refused") from None
    try:
        out, _ = p.communicate(prompt.encode(), timeout=limit)
        return out.decode(errors="replace"), p.returncode
    except subprocess.TimeoutExpired:
        raise httpx.ReadTimeout(f"the claude program gave no answer in {limit:.0f} s") from None
    finally:
        with contextlib.suppress(ProcessLookupError, PermissionError):  # nothing of the group is left
            os.killpg(p.pid, signal.SIGKILL)
        p.wait()


def _events(out: str) -> list[dict]:
    """One JSON object per line; a line that is none, such as a warning, is left out."""
    got = []
    for text in out.splitlines():
        try:
            got.append(json.loads(text))
        except ValueError:
            continue
    return [e for e in got if isinstance(e, dict)]


def _read(events: list[dict], code: int) -> Reply:
    begin = next((e for e in events if e.get("subtype") == "init"), {})
    end = next((e for e in reversed(events) if e.get("type") == "result"), {})
    limit = _dict(next((e.get("rate_limit_info") for e in reversed(events) if e.get("type") == "rate_limit_event"), {}))
    _note_use(limit)
    if end.get("is_error") is False:
        _as_agreed(begin, limit)
        return _answer(end)
    for says, finish in (("max_output_tokens", "length"), ("refusal", "refusal")):
        if says in (end.get("api_error"), end.get("stop_reason")):  # its text is the program's own words, no answer
            _as_agreed(begin, limit)
            return _answer(end)._replace(text="", finish=finish)
    said = str(end.get("result") or "")
    if not end:
        raise ServiceError(f"the claude program ended with {code} and no answer")
    raise ServiceError(said, _count(end.get("api_error_status")), _category(events, end, limit, said))


def _as_agreed(begin: dict, limit: dict) -> None:
    """Refuse an answer that another account paid for, or that was made with tools."""
    if begin.get("apiKeySource") != "none":
        raise ServiceError("the claude program used an API key, not the subscription", category="key")
    if begin.get("tools") or begin.get("mcp_servers"):
        raise ServiceError("the claude program had tools", category="refused")
    if limit.get("isUsingOverage"):
        raise ServiceError("the subscription's limit is reached and the answer was billed as extra", category="quota")


def _category(events: list[dict], end: dict, limit: dict, said: str) -> Category | None:
    names = [end.get("api_error"), *(e.get(k) for e in reversed(events) for k in ("api_error", "error"))]
    found: list[Category] = [CATEGORIES[n] for n in names if isinstance(n, str) and n in CATEGORIES]
    if limit.get("status") == "rejected" or "quota" in found or said.startswith(LIMIT_WORDS):
        return "quota"
    if any(words in said for words in SIGN_IN_WORDS):
        return "key"
    return found[0] if found else None  # None: the HTTP status says it


def _answer(end: dict) -> Reply:
    u, models = _dict(end.get("usage")), _dict(end.get("modelUsage"))
    fresh, cached = _count(u.get("input_tokens")), _count(u.get("cache_read_input_tokens"))
    written = _count(u.get("cache_creation_input_tokens"))
    turns = end.get("num_turns")
    cut = end.get("stop_reason") == "max_tokens" or (isinstance(turns, int) and turns > 1)  # it went on after a cut
    reason = end.get("stop_reason")
    return Reply(
        text=str(end.get("result") or ""),
        input_tokens=None if fresh is None else _count(fresh + (cached or 0) + (written or 0), 1),
        output_tokens=_count(u.get("output_tokens"), 1),
        cached_tokens=cached,
        thinking_tokens=_count(_dict(u.get("output_tokens_details")).get("thinking_tokens")),
        model=" + ".join(sorted(models)) or None,
        finish="length" if cut else reason if isinstance(reason, str) else None,
    )


def _note_use(limit: dict) -> None:
    """Keep the share of the limit that is used, and write a warning for each further percent of it."""
    share, again = limit.get("utilization"), limit.get("resetsAt")
    if not isinstance(share, (int, float)) or not isinstance(again, (int, float)):
        return
    if limit.get("status") != "allowed" and round(share * 100) != round(_used.get("share", 0) * 100):
        log("subscription_limit_near", "warning", used=share, limit=limit.get("rateLimitType"), resets_at=again)
    _used.update(share=float(share), again=float(again))


def _room_left() -> None:
    """LA_CLAUDE_STOP_AT leaves the rest of the subscription's limit for the person's other work."""
    most = settings.number("LA_CLAUDE_STOP_AT")
    if _used.get("share", 0) >= most and time.time() < _used["again"]:
        raise ServiceError(f"{_used['share']:.0%} of the subscription's limit is used", category="quota")
