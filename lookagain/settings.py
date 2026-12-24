"""Every environment variable this repository reads, declared once: its type, default and limits.

config.py turns them into the values the code uses; no other file reads the environment.
A value of the wrong type or outside its limits stops the program with the variable's name.
Secrets are only ever named, never printed. `.env.example` lists the same names.
"""

from __future__ import annotations

import os
from dataclasses import dataclass


class SettingError(ValueError):
    """A setting has a value the program cannot use. The message names it and never shows a secret."""


@dataclass(frozen=True)
class Setting:
    name: str
    default: str | None = None
    kind: type = str
    low: float | None = None
    high: float | None = None
    choices: tuple[str, ...] = ()
    secret: bool = False


_ALL = (
    # The model
    Setting("LA_MODEL"),
    Setting("LA_MODEL_MATCH"),  # another model for one job; empty: LA_MODEL
    Setting("LA_MODEL_READ_ACK"),
    Setting("LA_MODEL_ASK_CARD"),
    Setting("LA_MODEL_REPLAN"),
    Setting("LA_MODEL_READ_STATUS"),
    Setting("LA_MODEL_READ_OPEN"),
    Setting("LA_MODEL_VIA", choices=("direct", "fal", "nasiko", "claude-cli")),
    Setting("CLAUDE_BIN"),  # where the claude program is; empty: on the PATH
    Setting("LA_CLAUDE_STOP_AT", "1", float, 0, 1),  # the share of the subscription's limit the calls may reach
    Setting("GEMINI_API_KEY", secret=True),
    Setting("FAL_KEY", secret=True),
    Setting("FAL_KEY_B64", secret=True),
    Setting("ANTHROPIC_API_KEY", secret=True),
    Setting("LA_MODEL_RETRIES", "1", int, 0, 5),
    Setting("LA_CREW", "1", choices=("0", "1")),
    # Brakes and waits
    Setting("LA_MAX_TOKENS_PER_RUN", "300000", int, 1),
    Setting("LA_MAX_TOKENS_PER_DAY", "3000000", int, 1),
    Setting("LA_MAX_ORDERS_PER_MINUTE", "200", int, 1),
    Setting("LA_MAX_SUPPLIER_ERRORS", "3", int, 1),
    Setting("LA_GRANT_TTL_S", None, float, 0),
    Setting("LA_STOP_STALE_S", "5", float, 0),
    Setting("LA_TIME_SCALE", "10", float, 0.001),
    Setting("LA_HUMAN_SCALE", "360", float, 0.001),
    Setting("LA_WEEK_S", "30", float, 0),
    Setting("LA_RUN_TIMEOUT_S", "2400", float, 0),
    Setting("LA_HELD_LIMIT_S", "900", float, 0),
    Setting("LA_OPERATOR_RESUME_S", "30", float, 0),
    Setting("LA_KEEP_FINISHED", choices=("0", "1")),
    Setting("LA_KEEP_SINCE", "inf", float),
    # Where things are
    Setting("LA_RUNS_DIR"),
    Setting("LA_SECRETS_DIR"),
    Setting("LA_WEB_HOST", "127.0.0.1"),
    Setting("LA_WEB_CERT"),  # a certificate and its key: the console then speaks HTTPS
    Setting("LA_WEB_CERT_KEY"),
    Setting("LA_WEB_PORT", "8700", int, 1, 65535),
    Setting("LA_DISTRIBUTOR_URL", "http://127.0.0.1:8701"),
    Setting("NEO4J_URI", "bolt://127.0.0.1:7687"),
    Setting("NEO4J_USERNAME"),
    Setting("NEO4J_PASSWORD", secret=True),
    Setting("NEO4J_DATABASE"),
    Setting("LA_RELATE_AUTH_FILE"),
    Setting("LA_RELATE_HTTP", "http://127.0.0.1:7474"),
    Setting("LA_RELATE_MCP", "http://127.0.0.1:7688/mcp"),
    Setting("LA_MEMORY_VIA", choices=("direct", "nasiko")),
    Setting("LA_DIAGRID_PROJECT", "look-again"),
    Setting("LA_STATE_STORE", "kvstore"),
    Setting("LA_ARCHIVE_STORE", "kvstore"),
    Setting("DAPR_GRPC_ENDPOINT"),
    Setting("DAPR_HTTP_ENDPOINT"),
    Setting("DAPR_API_TOKEN", secret=True),
    Setting("DAPR_APP_ID", "look-again"),
    Setting("DAPR_GRPC_PORT", "50001", int, 1, 65535),
    Setting("NASIKO_URL", "http://localhost:8080"),
    Setting("NASIKO_OTLP_ENDPOINT"),
    Setting("NASIKO_OTLP_HEADERS", "", secret=True),
    Setting("NASIKO_TOKEN", secret=True),
    Setting("NASIKO_USERNAME"),
    Setting("NASIKO_PASSWORD", secret=True),
    Setting("NASIKO_LLM_TOKEN", secret=True),
    Setting("NASIKO_MCP_TOKEN", secret=True),
    Setting("LA_FAL_OPENAI_PORT", "8790", int, 1, 65535),
    Setting("LA_FAL_OPENAI_MAX_TOKENS", "8000", int, 1, 64000),
    Setting("LA_FAL_OPENAI_PER_MINUTE", "120", int, 1),
    Setting("LA_FAL_OPENAI_FOR_NASIKO", "http://host.docker.internal:8790/v1"),
    Setting("LA_RELATE_MCP_FOR_NASIKO", "http://host.docker.internal:7688/mcp"),
    # scripts/stack.sh and the scripts beside it
    Setting("LA_TARGET", "local", choices=("local", "catalyst")),
    Setting("LA_PORT_OFFSET", "0", int, 0, 6000),
    Setting("LA_REDIS_PORT", "6380", int, 1, 65535),
    Setting("LA_PLACEMENT_PORT", "50005", int, 1, 65535),
    Setting("LA_SCHEDULER_PORT", "50006", int, 1, 65535),
    Setting("DAPR_HTTP_PORT", "3500", int, 1, 65535),
    Setting("DAPR_LOG_LEVEL", "warn", choices=("debug", "info", "warn", "error", "fatal")),
    Setting("DAPR_BIN"),
    Setting("LA_DIAGRID_APP_ID", "look-again"),
    Setting("NASIKO_DIR", ".nasiko"),
    Setting("NASIKO_REV"),
    Setting("LA_NASIKO_PRIVATE_MCP", "0", choices=("0", "1")),
    Setting("LA_ENV_FILE", ".env"),
    Setting("CHROME"),
    # Special runs
    Setting("LA_RUN_TYPE", choices=("recorded", "fault", "live", "check", "exam")),  # set by the code, for the trace
    Setting("LA_WORKFLOW_VERSION", choices=("1",)),
    Setting("LA_BOOT"),  # set by the code: names one worker start
    Setting("LA_TEST_RELATE", choices=("0", "1")),
    Setting("ELEVENLABS_API_KEY", secret=True),
    Setting("LA_NARRATOR", "HfuFKHErBc2VJzyaFkGb"),
)
SETTINGS = {s.name: s for s in _ALL}


def _checked(s: Setting, raw: str) -> str:
    def bad(why: str) -> SettingError:
        return SettingError(f"{s.name} {why}" + ("" if s.secret else f", not {raw!r}"))

    if s.choices and raw not in s.choices:
        raise bad(f"must be one of {', '.join(s.choices)}")
    if s.kind is not str:
        try:
            value = s.kind(raw)
        except ValueError:
            raise bad("must be a whole number" if s.kind is int else "must be a number") from None
        if (s.low is not None and value < s.low) or (s.high is not None and value > s.high):
            raise bad(f"must be from {s.low} to {s.high}" if s.high is not None else f"must be at least {s.low}")
    return raw


def find(name: str) -> str | None:
    """The value as text: the environment's, else the default. An empty variable counts as unset."""
    s = SETTINGS[name]
    raw = os.environ.get(name)
    return _checked(s, raw) if raw else s.default


def text(name: str) -> str:
    return find(name) or ""


def number(name: str) -> float:
    return float(text(name))


def whole(name: str) -> int:
    return int(text(name))


def check_all() -> None:
    """Read every setting once, so a bad value is reported at the start and not in the middle of a run."""
    for name in SETTINGS:
        find(name)


def put(name: str, value: str | None) -> None:
    """Set a declared variable for this process and the ones it starts; None removes it."""
    if name not in SETTINGS:
        raise KeyError(name)
    if value is None:
        os.environ.pop(name, None)
    else:
        os.environ[name] = value


MODEL_JOBS = (
    "LA_MODEL_MATCH",
    "LA_MODEL_READ_ACK",
    "LA_MODEL_ASK_CARD",
    "LA_MODEL_REPLAN",
    "LA_MODEL_READ_STATUS",
    "LA_MODEL_READ_OPEN",
)
# What names a model or pays for one. LA_MEMORY_VIA is here because Nasiko's gateway needs its login too.
MODEL_SETTINGS = (
    "LA_MODEL",
    *MODEL_JOBS,
    "LA_MODEL_VIA",
    "LA_MEMORY_VIA",
    *("GEMINI_API_KEY", "FAL_KEY", "FAL_KEY_B64", "ANTHROPIC_API_KEY", "NASIKO_LLM_TOKEN"),
)


def without_a_model() -> None:
    """For a run that is meant for the stand-in: no model named, for no job, and no key to reach one with, here
    and in every process started from here. scripts/crash_run.sh unsets the same names."""
    for name in MODEL_SETTINGS:
        put(name, None)


def for_child(**extra: str) -> dict[str, str]:
    """This process's environment for a process it starts, with `extra` on top."""
    return {**os.environ, **extra}


def only(names: tuple[str, ...], **extra: str) -> dict[str, str]:
    """An environment with nothing but these variables of this process's, for a program that must see no key."""
    return {n: os.environ[n] for n in names if n in os.environ} | extra


def force(values: dict[str, str]) -> None:
    """Set variables other libraries read (proxies, telemetry switches), whatever the shell says."""
    os.environ.update(values)
