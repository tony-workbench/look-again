"""Which code this is: the Git commit and whether files were changed since."""

from __future__ import annotations

import subprocess
from functools import lru_cache

from .config import ROOT


def _git(*args: str) -> str:
    try:
        r = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, timeout=10, check=True)
    except (OSError, subprocess.SubprocessError):  # no git here, or not a checkout
        return ""
    return r.stdout.strip()


@lru_cache(maxsize=1)
def code_version() -> dict[str, str | bool | None]:
    """{"commit": full id or None, "dirty": True when a tracked file differs from it}."""
    commit = _git("rev-parse", "HEAD")
    if not commit:
        return {"commit": None, "dirty": None}
    return {
        "commit": commit,
        "dirty": bool(_git("status", "--porcelain", "--untracked-files=no", "--", "lookagain", "policy", "scripts")),
    }
