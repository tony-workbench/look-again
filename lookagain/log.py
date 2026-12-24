"""One JSON line per event on stderr, so a run can be followed by exact fields.

    log("order_refused", level="warning", run="s0", line=44, status=409)
    log("graph_unreachable", level="error", code=error_code(exc))

Every line has `time` (UTC), `level`, `service` and `event`; name the rest as run, instance, line,
request, route, status, code. Pass an exception through `error_code`: its text can hold an address,
a login or a supplier's words, so only its type is written.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

_logger = logging.getLogger("lookagain")
_SECRET_FIELD = re.compile(r"(^|_)(key|secret|token|password|authorization|cookie)$", re.I)


def utc_now(ts: float | None = None) -> str:
    """The time as UTC ISO 8601 with a Z; `ts` is a time.time() value, now when left out."""
    at = datetime.now(timezone.utc) if ts is None else datetime.fromtimestamp(ts, timezone.utc)
    return at.isoformat(timespec="milliseconds").replace("+00:00", "Z")


class _Stderr(logging.Handler):
    """Writes to the stderr of the moment, so a test or a caller that swaps it still sees the lines."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            sys.stderr.write(record.getMessage() + "\n")
            sys.stderr.flush()
        except (OSError, ValueError):  # stderr is closed: a log line never stops the program
            pass


def _setup() -> None:
    if not _logger.handlers:
        _logger.addHandler(_Stderr())
        _logger.setLevel(logging.INFO)
        _logger.propagate = False


def error_code(exc: BaseException) -> str:
    """A fixed name for an error, safe to log: its type, and the HTTP or gRPC status when it has one."""
    name = type(exc).__name__
    status = getattr(getattr(exc, "response", None), "status_code", None)
    code = getattr(exc, "code", None)
    if status is None and callable(code):
        status = getattr(code(), "name", None)
    return f"{name}:{status}" if status is not None else name


def _service() -> str:
    return Path(sys.argv[0] or "python").stem.replace("__main__", "lookagain") or "python"


def log(event: str, level: str = "info", **fields: object) -> None:
    """Write one event. A field named like a secret is replaced, whatever it holds."""
    _setup()
    row: dict[str, object] = {"time": utc_now(), "level": level, "service": _service(), "event": event}
    row |= {k: "[removed]" if _SECRET_FIELD.search(k) else v for k, v in fields.items() if v is not None}
    _logger.log(logging.getLevelNamesMapping().get(level.upper(), logging.INFO), json.dumps(row, default=str))
